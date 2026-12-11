"""Exercise alert freezes alongside real incident state, queue, and freeze managers."""

import asyncio
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import yaml
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.config.validation import InhibitRule
from app.im.application import Application
from app.im.chain.chain import Chain
from app.im.template import (
    incident_notifications_new_firing,
    incident_notifications_partial_resolved,
    incident_notifications_status_update,
)
from app.incident.freeze import FreezeSource
from app.incident.incident import Incident
from app.incident.incidents import Incidents
from app.inhibition.manager import InhibitionManager
from app.maintenance.manager import MaintenanceManager
from app.maintenance.models import MaintenanceWindow
from app.queue.constants import QueueItemType
from app.queue.manager import AsyncQueueManager
from app.queue.queue import AsyncQueue
from app.route.route import MainRoute
from app.routes import create_router
from app.ui.authentication.manager import UserAuthenticationManager
from app.ui.authentication.models.auth_session import AuthSession
from app.ui.authentication.models.auth_user import AuthUser
from app.ui.authentication.session_store import FileSessionStore
from tests.utils import create_alert_payload

START = datetime(2026, 12, 1, tzinfo=UTC)


def at(seconds):
    return START + timedelta(seconds=seconds)


def alert_payload(name, severity, *fingerprints):
    payload = create_alert_payload(alertname=name, severity=severity)
    alert = payload['alerts'][0]
    payload['alerts'] = [
        {**alert, 'fingerprint': fingerprint, 'labels': {**alert['labels'], 'instance': fingerprint}}
        for fingerprint in fingerprints
    ]
    return payload


def make_manager(app, incidents, queue, windows, now):
    store = SimpleNamespace(windows_list=lambda: windows)
    maintenance = MaintenanceManager(store, incidents, app, queue, now=now)
    inhibition = InhibitionManager(
        [InhibitRule(
            source_matchers=['severity = "critical"'],
            target_matchers=['severity = "warning"'],
            equal=['service'],
        )],
        incidents,
        app,
        queue,
    )
    inhibition.attach_maintenance_manager(maintenance)
    route = MainRoute('default', 'on-call')
    return AsyncQueueManager(queue, app, incidents, {}, route, inhibition, maintenance)


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    class Clock(datetime):
        current = START

        @classmethod
        def now(cls, tz=None):
            return cls.current.astimezone(tz)

    monkeypatch.setattr('app.incident.incident.datetime', Clock)
    monkeypatch.setattr('app.queue.queue.datetime', Clock)
    monkeypatch.setattr('app.queue.handlers.alert_handler.datetime', Clock)
    monkeypatch.setattr('app.queue.handlers.alert_freeze_handler.datetime', Clock)
    monkeypatch.setattr('app.queue.handlers.status_update_handler.datetime', Clock)
    environment = SimpleNamespace(incidents_path=tmp_path, storage_backend='filesystem')
    monkeypatch.setattr('app.incident.incident.get_environment_config', lambda: environment)
    monkeypatch.setattr('app.incident.incidents.get_environment_config', lambda: environment)
    monkeypatch.setattr('app.storage.get_environment_config', lambda: environment)

    config = Mock(INCIDENT_ACTUAL_VERSION='v3.7.0')
    config.messenger.type = 'slack'
    config.incident.timeouts = {'firing': '5m', 'unknown': '10m', 'resolved': '30m', 'closed': '1d'}
    config.incident.notifications.new_firing = False
    config.incident.notifications.partial_resolved = False
    monkeypatch.setattr('app.incident.incident.get_config', lambda: config)
    monkeypatch.setattr('app.incident.incidents.get_config', lambda: config)
    monkeypatch.setattr('app.queue.handlers.alert_handler.get_config', lambda: config)

    app = Application.__new__(Application)
    app.type = 'slack'
    app.url = app.public_url = 'https://slack.test'
    app.team = 'team'
    app.channels = {'default': {'id': 'C1'}}
    app.chains = {'on-call': Chain('on-call', [{'user': 'primary'}, {'wait': '1m'}, {'user': 'backup'}])}
    app.provider = SimpleNamespace(descriptor=SimpleNamespace(refresh_inhibition_source=False))
    app._async_tasks = set()
    app.form_body_header_status_icons = Mock(return_value=('body', 'header', 'icons'))
    app.create_incident_message = AsyncMock(return_value='123.456')
    app.update = AsyncMock()
    app.update_incident_message = AsyncMock()
    app.post_unfreeze_notification = AsyncMock()
    app.notify = AsyncMock(return_value=200)

    incidents = Incidents([])
    queue = AsyncQueue()
    windows = []
    return make_manager(app, incidents, queue, windows, Clock.now), Clock, windows


async def drain(manager, clock, seconds):
    clock.current = at(seconds)
    while manager.queue.items and manager.queue.items[0].datetime <= clock.current:
        await manager.queue_handle_once()


async def webhook(manager, clock, seconds, payload):
    await manager.queue.put(at(seconds), QueueItemType.ALERT, data=payload)
    await drain(manager, clock, seconds)
    incident = manager.incidents.get(payload)
    assert incident is not None
    return incident


def schedule(manager, incident, event):
    return [item for item in manager.queue.items if item.uniq_id == incident.uniq_id and item.type == event]


def api_app(manager, auth_manager=None):
    app = FastAPI()
    app.state.queue_manager = manager
    app.state.messenger = manager.application
    app.state.incidents = manager.incidents
    app.include_router(create_router('', auth_manager=auth_manager))
    return app


@pytest.mark.asyncio
async def test_partial_alert_freeze_preserves_step_schedule(runtime):
    manager, clock, _ = runtime
    incident = await webhook(manager, clock, 0, alert_payload('Target', 'warning', 'a', 'b'))
    pending = schedule(manager, incident, QueueItemType.CHAIN_STEP)
    assert [(item.identifier, item.datetime) for item in pending] == [(1, at(60))]

    clock.current = at(10)
    assert await manager.alert_freeze_handler.freeze(incident, 'a', at(90))

    assert incident.status == 'firing'
    assert schedule(manager, incident, QueueItemType.CHAIN_STEP) == pending
    assert [item.datetime for item in schedule(manager, incident, QueueItemType.UPDATE_STATUS)] == [at(300)]


@pytest.mark.asyncio
async def test_alert_freeze_during_inhibition_counts_active_time_once(runtime):
    manager, clock, _ = runtime
    target = await webhook(manager, clock, 0, alert_payload('Target', 'warning', 'target'))
    source_payload = alert_payload('Source', 'critical', 'source')
    source = await webhook(manager, clock, 10, source_payload)
    assert target.parents == [source.uniq_id]
    assert target.chain_active_seconds == 10
    assert not schedule(manager, target, QueueItemType.CHAIN_STEP)

    clock.current = at(20)
    assert await manager.alert_freeze_handler.freeze(target, 'target', at(30))
    assert target.status == 'resolved'
    await drain(manager, clock, 30)
    assert target.status == 'firing'
    assert target.parents == [source.uniq_id]
    assert not schedule(manager, target, QueueItemType.CHAIN_STEP)

    resolved_source = deepcopy(source_payload)
    resolved_source['status'] = resolved_source['alerts'][0]['status'] = 'resolved'
    await webhook(manager, clock, 40, resolved_source)

    assert not target.is_frozen
    assert target.chain_active_seconds == 10
    assert [(item.identifier, item.datetime) for item in schedule(manager, target, QueueItemType.CHAIN_STEP)] == [
        (1, at(90)),
    ]

    await drain(manager, clock, 90)
    assert all(step['done'] for step in target.chain_steps)
    values = [call.args[1]['value'] for call in manager.application.notify.await_args_list if call.args[0] is target]
    assert values == ['primary', 'backup']


@pytest.mark.asyncio
async def test_inhibition_resume_preserves_public_updated_and_schedule_after_restart(runtime):
    manager, clock, _ = runtime
    target = await webhook(manager, clock, 0, alert_payload('Target', 'warning', 'target'))
    original_updated = target.updated
    source_payload = alert_payload('Source', 'critical', 'source')
    await webhook(manager, clock, 10, source_payload)
    resolved_source = deepcopy(source_payload)
    resolved_source['status'] = resolved_source['alerts'][0]['status'] = 'resolved'
    await webhook(manager, clock, 20, resolved_source)

    assert not target.is_frozen
    assert target.updated == original_updated
    assert [item.datetime for item in schedule(manager, target, QueueItemType.CHAIN_STEP)] == [at(70)]

    clock.current = at(25)
    stored = Incident.load(target.get_current_filename(), target.config)
    assert stored.updated == original_updated
    queue = await AsyncQueue.recreate_queue(Incidents([stored]))
    assert [(item.identifier, item.datetime) for item in queue.items if item.type == QueueItemType.CHAIN_STEP] == [
        (1, at(70)),
    ]


@pytest.mark.asyncio
async def test_ordinary_restart_keeps_existing_relative_chain_schedule(runtime):
    manager, clock, _ = runtime
    incident = await webhook(manager, clock, 0, alert_payload('Target', 'warning', 'a'))
    assert [item.datetime for item in schedule(manager, incident, QueueItemType.CHAIN_STEP)] == [at(60)]

    clock.current = at(100)
    stored = Incident.load(incident.get_current_filename(), incident.config)
    queue = await AsyncQueue.recreate_queue(Incidents([stored]))
    assert [(item.identifier, item.datetime) for item in queue.items if item.type == QueueItemType.CHAIN_STEP] == [
        (1, at(160)),
    ]


@pytest.mark.asyncio
async def test_freezing_inhibition_source_releases_target_and_refiring_reapplies(runtime):
    manager, clock, _ = runtime
    target = await webhook(manager, clock, 0, alert_payload('Target', 'warning', 'target'))
    source = await webhook(manager, clock, 10, alert_payload('Source', 'critical', 'source'))
    assert target.parents == [source.uniq_id]

    clock.current = at(20)
    assert await manager.alert_freeze_handler.freeze(source, 'source', at(100))
    await drain(manager, clock, 20)
    assert source.status == 'resolved'
    assert source.childs == target.parents == []
    assert [item.datetime for item in schedule(manager, target, QueueItemType.UPDATE_STATUS)] == [at(300)]
    assert [item.datetime for item in schedule(manager, target, QueueItemType.CHAIN_STEP)] == [at(70)]

    clock.current = at(30)
    assert await manager.alert_freeze_handler.unfreeze(source, 'source')
    assert source.status == 'firing'
    assert target.parents == [source.uniq_id]
    assert source.childs == [target.uniq_id]
    assert not schedule(manager, target, QueueItemType.CHAIN_STEP)
    assert target.chain_active_seconds == 20


@pytest.mark.asyncio
async def test_source_resolution_releases_all_targets_if_messenger_edit_fails(runtime):
    manager, clock, _ = runtime
    target_a = await webhook(manager, clock, 0, alert_payload('Target A', 'warning', 'a'))
    target_b = await webhook(manager, clock, 0, alert_payload('Target B', 'warning', 'b'))
    source = await webhook(manager, clock, 10, alert_payload('Source', 'critical', 'source'))
    assert set(source.childs) == {target_a.uniq_id, target_b.uniq_id}

    manager.application.update_incident_message.reset_mock()
    manager.application.update_incident_message.side_effect = [RuntimeError('message edit failed'), None]
    clock.current = at(20)
    assert await manager.alert_freeze_handler.freeze(source, 'source', at(100))

    assert source.status == 'resolved'
    assert source.childs == target_a.parents == target_b.parents == []
    assert manager.application.update_incident_message.await_count == 2
    for target in (target_a, target_b):
        assert not Incident.load(target.get_current_filename(), target.config).parents
        assert [item.datetime for item in schedule(manager, target, QueueItemType.CHAIN_STEP)] == [at(70)]


@pytest.mark.asyncio
async def test_manual_incident_expiry_leaves_alert_frozen(runtime):
    manager, clock, _ = runtime
    incident = await webhook(manager, clock, 0, alert_payload('Target', 'warning', 'a'))
    clock.current = at(10)
    await manager.application.apply_time_freeze(incident, at(30), manager.queue, FreezeSource.TIME)
    clock.current = at(20)
    assert await manager.alert_freeze_handler.freeze(incident, 'a', at(40))

    await drain(manager, clock, 30)
    assert not incident.is_frozen
    assert incident.status == 'resolved'
    assert incident.get_frozen_alert('a') is not None
    assert incident.chain_active_seconds == 10
    assert len(schedule(manager, incident, QueueItemType.UPDATE_STATUS)) <= 1

    await drain(manager, clock, 40)
    assert incident.status == 'firing'
    assert not incident.frozen_alerts
    assert [item.datetime for item in schedule(manager, incident, QueueItemType.UPDATE_STATUS)] == [at(300)]


@pytest.mark.asyncio
async def test_resolved_alert_holds_incident_open_even_while_incident_is_frozen(runtime):
    manager, clock, _ = runtime
    payload = alert_payload('Target', 'warning', 'a')
    payload['status'] = payload['alerts'][0]['status'] = 'resolved'
    incident = await webhook(manager, clock, 0, payload)
    clock.current = at(10)
    await manager.application.apply_time_freeze(incident, at(2200), manager.queue, FreezeSource.TIME)
    assert await manager.alert_freeze_handler.freeze(incident, 'a', at(2000))

    await drain(manager, clock, 1800)
    assert incident.status == 'resolved'
    assert incident.is_frozen
    assert incident.get_frozen_alert('a') is not None
    await drain(manager, clock, 2000)
    assert incident.status == 'closed'
    assert incident.is_frozen
    assert not incident.frozen_alerts
    await drain(manager, clock, 2200)
    assert not incident.is_frozen

    async with AsyncClient(transport=ASGITransport(app=api_app(manager)), base_url='http://test') as client:
        response = await client.post(
            f'/api/incidents/{incident.uniq_id}/alerts/a/freeze', json={'until': at(2300).isoformat()},
        )
    assert response.status_code == 409
    assert not incident.frozen_alerts


@pytest.mark.asyncio
async def test_alert_expiry_keeps_maintenance_window_active(runtime):
    manager, clock, windows = runtime
    windows.append(MaintenanceWindow(at(10), at(30), ['severity = "warning"']))
    await manager.maintenance_manager.schedule_window_starts()
    incident = await webhook(manager, clock, 0, alert_payload('Target', 'warning', 'a'))
    clock.current = at(5)
    assert await manager.alert_freeze_handler.freeze(incident, 'a', at(20))

    await drain(manager, clock, 10)
    assert incident.frozen_by_maintenance
    assert incident.frozen_until == at(30)
    await drain(manager, clock, 20)
    assert incident.status == 'firing'
    assert incident.frozen_by_maintenance
    assert incident.frozen_until == at(30)
    assert not incident.frozen_alerts
    assert not schedule(manager, incident, QueueItemType.CHAIN_STEP)
    assert incident.chain_active_seconds == 5

    await drain(manager, clock, 30)
    assert not incident.is_frozen
    assert [item.datetime for item in schedule(manager, incident, QueueItemType.UPDATE_STATUS)] == [at(300)]
    stored = Incident.load(incident.get_current_filename(), incident.config)
    assert not stored.is_frozen
    assert not stored.frozen_alerts
    assert stored.chain_active_seconds == 5


@pytest.mark.asyncio
async def test_stale_status_event_cannot_advance_current_status(runtime):
    manager, clock, _ = runtime
    incident = await webhook(manager, clock, 0, alert_payload('Target', 'warning', 'a'))
    await manager.queue.put(at(30), QueueItemType.UPDATE_STATUS, incident.uniq_id)
    await drain(manager, clock, 30)

    assert incident.status == 'firing'
    assert [item.datetime for item in schedule(manager, incident, QueueItemType.UPDATE_STATUS)] == [at(300)]
    await drain(manager, clock, 300)
    assert incident.status == 'unknown'


@pytest.mark.asyncio
async def test_http_freeze_and_refiring_webhook_preserve_inhibition_links(runtime):
    manager, clock, _ = runtime
    target_a = await webhook(manager, clock, 0, alert_payload('Target A', 'warning', 'a'))
    target_b = await webhook(manager, clock, 0, alert_payload('Target B', 'warning', 'b'))
    source = await webhook(manager, clock, 10, alert_payload('Source', 'critical', 'source'))
    assert set(source.childs) == {target_a.uniq_id, target_b.uniq_id}

    first_target_refresh = asyncio.Event()
    finish_refresh = asyncio.Event()

    async def refresh(incident):
        if incident in (target_a, target_b) and not first_target_refresh.is_set():
            first_target_refresh.set()
            await finish_refresh.wait()

    manager.application.update_incident_message.side_effect = refresh
    clock.current = at(20)
    async with AsyncClient(transport=ASGITransport(app=api_app(manager)), base_url='http://test') as client:
        response = await asyncio.wait_for(
            client.post(
                f'/api/incidents/{source.uniq_id}/alerts/source/freeze',
                json={'until': at(100).isoformat()},
            ),
            timeout=1,
        )
        assert response.status_code == 200
        assert source.status == 'resolved'
        assert target_a.parents == target_b.parents == []
        assert not first_target_refresh.is_set()

        worker = asyncio.create_task(drain(manager, clock, 20))
        try:
            await asyncio.wait_for(first_target_refresh.wait(), timeout=2)
            response = await asyncio.wait_for(
                client.post(
                    f'/api/incidents/{target_a.uniq_id}/alerts/a/freeze',
                    json={'until': at(90).isoformat()},
                ),
                timeout=1,
            )
            assert response.status_code == 200
            assert target_a.get_frozen_alert('a') is not None
        finally:
            finish_refresh.set()
            await worker

    await webhook(manager, clock, 21, alert_payload('Source', 'critical', 'source', 'fresh'))
    assert source.status == 'firing'
    assert source.get_frozen_alert('source') is not None
    assert target_a.parents == target_b.parents == [source.uniq_id]
    assert set(source.childs) == {target_a.uniq_id, target_b.uniq_id}


@pytest.mark.parametrize('fresh_webhook', [False, True])
@pytest.mark.asyncio
async def test_freeze_and_unfreeze_unknown_incident_preserves_original_close_deadline(runtime, fresh_webhook):
    manager, clock, _ = runtime
    manager.application.chains['on-call'] = Chain('on-call', [{'wait': '10m'}, {'user': 'backup'}])
    payload = alert_payload('Target', 'warning', 'a')
    incident = await webhook(manager, clock, 0, payload)
    await drain(manager, clock, 300)
    assert incident.status == 'unknown'
    assert incident.status_update_datetime == at(900)

    clock.current = at(305)
    assert await manager.alert_freeze_handler.freeze(incident, 'a', at(320))
    assert incident.status == 'resolved'
    assert not schedule(manager, incident, QueueItemType.CHAIN_STEP)
    manager.application.update.reset_mock()

    clock.current = at(310)
    assert await manager.alert_freeze_handler.unfreeze(incident, 'a')
    assert incident.status == 'resolved'
    assert [item.datetime for item in schedule(manager, incident, QueueItemType.UPDATE_STATUS)] == [at(900)]
    assert not schedule(manager, incident, QueueItemType.CHAIN_STEP)
    assert all(call.args[1] != 'firing' for call in manager.application.update.await_args_list)

    if fresh_webhook:
        refiring = await webhook(manager, clock, 311, payload)
        assert refiring is incident
        assert refiring.status == 'firing'
        assert [item.datetime for item in schedule(manager, refiring, QueueItemType.UPDATE_STATUS)] == [at(611)]
        assert len(schedule(manager, refiring, QueueItemType.CHAIN_STEP)) == 1
    else:
        await drain(manager, clock, 899)
        assert incident.status == 'resolved'
        await drain(manager, clock, 900)
        assert incident.status == 'closed'


@pytest.mark.parametrize('restart_at', [290, 310, 330])
@pytest.mark.asyncio
async def test_expiry_after_firing_timeout_and_restart_does_not_refire(runtime, restart_at):
    manager, clock, windows = runtime
    manager.application.chains['on-call'] = Chain('on-call', [{'wait': '10m'}, {'user': 'backup'}])
    payload = alert_payload('Target', 'warning', 'a', 'b')
    incident = await webhook(manager, clock, 0, payload)
    clock.current = at(10)
    assert await manager.alert_freeze_handler.freeze(incident, 'a', at(320))
    clock.current = at(20)
    assert await manager.alert_freeze_handler.freeze(incident, 'b', at(326))
    assert incident.status == 'resolved'

    clock.current = at(restart_at)
    stored = Incident.load(incident.get_current_filename(), incident.config)
    assert stored.status == 'resolved'
    assert {item['fingerprint']: item['frozen_until'] for item in stored.frozen_alerts} == {
        'a': at(320), 'b': at(326),
    }
    assert stored.status_update_datetime == at(300)
    incidents = Incidents([stored])
    queue = await AsyncQueue.recreate_queue(incidents)
    manager.application.update.reset_mock()
    restarted = make_manager(manager.application, incidents, queue, windows, clock.now)

    if restart_at < 326:
        await drain(restarted, clock, 320)
        assert stored.frozen_fingerprints == {'b'}
        assert stored.status == 'resolved'
        assert not schedule(restarted, stored, QueueItemType.CHAIN_STEP)

    expiry_at = max(326, restart_at)
    await drain(restarted, clock, expiry_at)
    assert not stored.frozen_alerts
    assert stored.status == 'closed'
    assert [item.datetime for item in schedule(restarted, stored, QueueItemType.UPDATE_STATUS)] == [
        at(expiry_at + timedelta(days=1).total_seconds()),
    ]
    assert not schedule(restarted, stored, QueueItemType.CHAIN_STEP)
    assert all(call.args[1] != 'firing' for call in restarted.application.update.await_args_list)
    restarted.application.notify.assert_not_awaited()

    refiring = await webhook(restarted, clock, expiry_at + 1, payload)
    assert refiring is not stored
    assert refiring.status == 'firing'
    assert len(schedule(restarted, refiring, QueueItemType.CHAIN_STEP)) == 1


@pytest.mark.asyncio
async def test_alert_actions_require_session_and_preserve_assignee(runtime, tmp_path):
    manager, clock, _ = runtime
    incident = await webhook(manager, clock, 0, alert_payload('Target', 'warning', 'a'))
    sessions = FileSessionStore(str(tmp_path / 'sessions'))
    now = datetime.now(UTC)
    session = AuthSession(
        session_id='a' * 64, user_id='U1', created_at=now, expires_at=now + timedelta(hours=1),
    )
    sessions.root_dir.mkdir()
    (sessions.root_dir / f'{session.session_id}.yaml').write_text(session.model_dump_json(), encoding='utf-8')
    auth = UserAuthenticationManager(
        Mock(), 'http://test/auth/callback', {'U1'},
        configured_users={'U1': AuthUser(id='U1', full_name='Alice', messenger='slack')},
        session_store=sessions,
    )
    base_path = f'/api/incidents/{incident.uniq_id}/alerts/a'
    body = {'until': at(100).isoformat()}

    async with AsyncClient(transport=ASGITransport(app=api_app(manager, auth)), base_url='http://test') as client:
        assert (await client.post(f'{base_path}/freeze', json=body)).status_code == 401
        assert (await client.post(f'{base_path}/unfreeze')).status_code == 401
        assert incident.status == 'firing'
        assert not schedule(manager, incident, QueueItemType.UNFREEZE_ALERT)

        client.cookies.set(auth.session_cookie_name, session.session_id)
        first, second = await asyncio.gather(
            client.post(f'{base_path}/freeze', json=body),
            client.post(f'{base_path}/freeze', json=body),
        )
        assert sorted((first.status_code, second.status_code)) == [200, 409]
        assert incident.status == 'resolved'
        assert incident.get_frozen_alert('a')['frozen_by'] == 'Alice'
        assert incident.assigned_user_id == ''
        assert not schedule(manager, incident, QueueItemType.CHAIN_STEP)
        assert [item.datetime for item in schedule(manager, incident, QueueItemType.UNFREEZE_ALERT)] == [at(100)]

        assert (await client.post(f'{base_path}/unfreeze')).status_code == 200
        assert (await client.post(f'{base_path}/unfreeze')).status_code == 409

    assert incident.status == 'firing'
    assert incident.assigned_user_id == ''
    assert not schedule(manager, incident, QueueItemType.UNFREEZE_ALERT)
    assert len(schedule(manager, incident, QueueItemType.CHAIN_STEP)) == 1


@pytest.mark.asyncio
async def test_independent_alert_expiries_survive_replacement_and_payload_changes(runtime):
    manager, clock, _ = runtime
    payload = alert_payload('Target', 'warning', 'a', 'b')
    incident = await webhook(manager, clock, 0, payload)

    clock.current = at(10)
    assert await manager.alert_freeze_handler.freeze(incident, 'a', at(30))
    clock.current = at(15)
    assert await manager.alert_freeze_handler.freeze(incident, 'b', at(50))
    assert incident.status == 'resolved'
    clock.current = at(20)
    assert await manager.alert_freeze_handler.unfreeze(incident, 'a')
    assert await manager.alert_freeze_handler.freeze(incident, 'a', at(40))
    assert {(item.data, item.datetime) for item in schedule(manager, incident, QueueItemType.UNFREEZE_ALERT)} == {
        ('a', at(40)), ('b', at(50)),
    }

    await webhook(manager, clock, 25, alert_payload('Target', 'warning', 'a'))
    rows = incident.get_table_data({})['_responsive_data']['alerts']
    assert [row['fingerprint'] for row in rows] == ['a', 'b']
    await manager.queue.put(at(30), QueueItemType.UNFREEZE_ALERT, incident.uniq_id, data='a')
    await drain(manager, clock, 30)
    assert incident.get_frozen_alert('a')['frozen_until'] == at(40)
    assert incident.get_frozen_alert('b')['frozen_until'] == at(50)

    await webhook(manager, clock, 35, payload)
    assert incident.status == 'resolved'
    await drain(manager, clock, 40)
    assert incident.status == 'firing'
    assert incident.frozen_fingerprints == {'b'}
    await drain(manager, clock, 50)
    assert incident.status == 'firing'
    assert not incident.frozen_alerts
    assert not schedule(manager, incident, QueueItemType.UNFREEZE_ALERT)


@pytest.mark.parametrize('operation', ['freeze', 'unfreeze'])
@pytest.mark.asyncio
async def test_failed_replacement_preserves_snapshot_and_queue(runtime, monkeypatch, operation):
    manager, clock, _ = runtime
    incident = await webhook(manager, clock, 0, alert_payload('Target', 'warning', 'a'))
    clock.current = at(10)
    if operation == 'unfreeze':
        assert await manager.alert_freeze_handler.freeze(incident, 'a', at(100))
    previous = Incident.load(incident.get_current_filename(), incident.config).serialize()
    previous_items = manager.queue.items.copy()

    def fail_replace(*_):
        raise OSError('test incident replacement failed')

    with monkeypatch.context() as patch:
        patch.setattr('app.storage.os.replace', fail_replace)
        attempt = (
            manager.alert_freeze_handler.freeze(incident, 'a', at(100))
            if operation == 'freeze'
            else manager.alert_freeze_handler.unfreeze(incident, 'a')
        )
        with pytest.raises(OSError, match='test incident replacement failed'):
            await attempt

    assert incident.serialize() == previous
    assert manager.queue.items == previous_items
    assert Incident.load(incident.get_current_filename(), incident.config).serialize() == previous


@pytest.mark.asyncio
async def test_refired_chain_and_expiry_are_consistent_when_thaw_is_interrupted(runtime, monkeypatch):
    manager, clock, _ = runtime
    incident = await webhook(manager, clock, 0, alert_payload('Target', 'warning', 'a'))
    clock.current = at(10)
    assert await manager.alert_freeze_handler.freeze(incident, 'a', at(100))
    incident.release()
    assert not incident.chain_steps

    clock.current = at(20)
    monkeypatch.setattr(
        type(manager.alert_handler), 'apply_alert_freeze_change', AsyncMock(side_effect=asyncio.CancelledError),
    )
    with pytest.raises(asyncio.CancelledError):
        await manager.alert_freeze_handler.unfreeze(incident, 'a')

    stored = Incident.load(incident.get_current_filename(), incident.config)
    assert stored.status == 'firing'
    assert not stored.frozen_alerts
    assert not schedule(manager, incident, QueueItemType.UNFREEZE_ALERT)
    assert [(item.identifier, item.datetime) for item in schedule(manager, incident, QueueItemType.CHAIN_STEP)] == [
        (0, at(20)), (1, at(80)),
    ]
    assert [item.datetime for item in schedule(manager, incident, QueueItemType.UPDATE_STATUS)] == [at(300)]
    queue = await AsyncQueue.recreate_queue(Incidents([stored]))
    assert [(item.identifier, item.datetime) for item in queue.items if item.type == QueueItemType.CHAIN_STEP] == [
        (0, at(20)), (1, at(80)),
    ]


@pytest.mark.asyncio
async def test_refiring_webhook_persists_released_chain_before_queue_sync(runtime, monkeypatch):
    manager, clock, _ = runtime
    payload = alert_payload('Target', 'warning', 'a')
    incident = await webhook(manager, clock, 0, payload)
    resolved = deepcopy(payload)
    resolved['status'] = resolved['alerts'][0]['status'] = 'resolved'
    await webhook(manager, clock, 10, resolved)
    incident.release()
    assert incident.status == 'resolved'
    assert not incident.chain_steps

    monkeypatch.setattr(
        type(manager.alert_handler), '_sync_status', AsyncMock(side_effect=asyncio.CancelledError),
    )
    with pytest.raises(asyncio.CancelledError):
        await webhook(manager, clock, 20, payload)

    stored = Incident.load(incident.get_current_filename(), incident.config)
    assert stored.status == 'firing'
    assert stored.firing_deadline == at(320)
    queue = await AsyncQueue.recreate_queue(Incidents([stored]))
    assert [(item.identifier, item.datetime) for item in queue.items if item.type == QueueItemType.CHAIN_STEP] == [
        (0, at(20)), (1, at(80)),
    ]
    assert [item.datetime for item in queue.items if item.type == QueueItemType.UPDATE_STATUS] == [at(320)]


@pytest.mark.asyncio
async def test_failed_refiring_chain_preparation_can_retry_in_live_runtime(runtime, monkeypatch):
    manager, clock, _ = runtime
    payload = alert_payload('Target', 'warning', 'a')
    incident = await webhook(manager, clock, 0, payload)
    resolved = deepcopy(payload)
    resolved['status'] = resolved['alerts'][0]['status'] = 'resolved'
    await webhook(manager, clock, 10, resolved)
    incident.release()
    before = incident.serialize()
    before_queue = manager.queue.items.copy()

    with monkeypatch.context() as failing:
        failing.setattr(
            Incident, '_prepare_refiring_chain', Mock(side_effect=RuntimeError('chain preparation failed')),
        )
        assert await webhook(manager, clock, 20, payload) is incident

    assert incident.serialize() == before
    assert Incident.load(incident.get_current_filename(), incident.config).serialize() == before
    assert manager.queue.items == before_queue

    assert await webhook(manager, clock, 21, payload) is incident
    assert incident.status == 'firing'
    assert incident.chain_steps[0]['done']
    assert [item.datetime for item in schedule(manager, incident, QueueItemType.CHAIN_STEP)] == [at(81)]
    assert [item.datetime for item in schedule(manager, incident, QueueItemType.UPDATE_STATUS)] == [at(321)]


@pytest.mark.parametrize('operation, recorded_deadline, expected_status', [
    ('freeze', False, 'resolved'),
    ('unfreeze', True, 'firing'),
    ('unfreeze', False, 'resolved'),
])
@pytest.mark.asyncio
async def test_startup_repairs_partial_freeze_snapshot(runtime, operation, recorded_deadline, expected_status):
    manager, clock, _ = runtime
    payload = alert_payload('Target', 'warning', 'a')
    incident = await webhook(manager, clock, 0, payload)
    clock.current = at(10)
    assert await manager.alert_freeze_handler.freeze(incident, 'a', at(100))
    snapshot = incident.serialize()
    if not recorded_deadline:
        snapshot.pop('firing_deadline')
    if operation == 'freeze':
        snapshot['status'] = 'firing'
    else:
        snapshot['frozen_alerts'] = []
    path = Path(incident.get_current_filename())
    path.write_text(yaml.safe_dump(snapshot), encoding='utf-8')
    path.with_suffix('.tmp').write_text('incomplete temporary write: [', encoding='utf-8')
    manager.application.update.reset_mock()
    manager.application.update_incident_message.reset_mock()

    clock.current = at(20)
    incidents = Incidents.create_or_load('slack', manager.application.public_url, manager.application.team)
    stored = incidents.get(payload)
    assert stored is not None
    assert stored.status == expected_status
    assert Incident.load(str(path), incident.config).status == expected_status
    queue = await AsyncQueue.recreate_queue(incidents)
    assert any(item.type == QueueItemType.CHAIN_STEP for item in queue.items) == (expected_status == 'firing')
    assert any(item.type == QueueItemType.UNFREEZE_ALERT for item in queue.items) == (operation == 'freeze')
    manager.application.update.assert_not_awaited()
    manager.application.update_incident_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_startup_restores_interrupted_inhibition_without_messages(runtime):
    manager, clock, windows = runtime
    target_payload = alert_payload('Target', 'warning', 'target')
    source_payload = alert_payload('Source', 'critical', 'source')
    target = await webhook(manager, clock, 0, target_payload)
    source = await webhook(manager, clock, 10, source_payload)
    clock.current = at(20)
    assert await manager.alert_freeze_handler.freeze(source, 'source', at(100))
    assert target.parents == []

    # Simulate a process exit after committing the thaw, before inhibition side effects.
    clock.current = at(30)
    assert source.unfreeze_alert('source')
    manager.application.update.reset_mock()
    manager.application.update_incident_message.reset_mock()

    incidents = Incidents.create_or_load('slack', manager.application.public_url, manager.application.team)
    queue = await AsyncQueue.recreate_queue(incidents)
    restarted = make_manager(manager.application, incidents, queue, windows, clock.now)
    restarted.inhibition_manager.restore_from_incidents()
    await restarted.inhibition_manager.reconcile_orphans()
    await restarted.inhibition_manager.restore_relationships()

    target = incidents.get(target_payload)
    source = incidents.get(source_payload)
    assert source is not None
    assert target is not None
    assert target.parents == [source.uniq_id]
    assert source.childs == [target.uniq_id]
    assert source.status == 'firing'
    assert not schedule(restarted, target, QueueItemType.CHAIN_STEP)
    manager.application.update.assert_not_awaited()
    manager.application.update_incident_message.assert_not_awaited()


@pytest.mark.parametrize('messaging_enabled', [True, False])
@pytest.mark.asyncio
async def test_frozen_alerts_keep_webhook_notifications(runtime, monkeypatch, caplog, messaging_enabled):
    from app.queue.handlers.alert_handler import get_config

    manager, clock, _ = runtime
    config = get_config()
    config.incident.notifications.new_firing = True
    config.incident.notifications.partial_resolved = True
    config.incident.notifications.status_update = True
    monkeypatch.setattr('app.im.application.get_config', lambda: config)
    app = manager.application
    app.provider.descriptor.messaging_enabled = messaging_enabled
    app.update = Application.update.__get__(app)
    app.type = 'slack' if messaging_enabled else 'none'
    app.notification_header = Mock()
    app.notification_template = Mock()
    app.users = Mock()
    app._users_config = {}
    app._post_notification = AsyncMock()
    firing = alert_payload('Target', 'warning', 'a', 'b')
    incident = await webhook(manager, clock, 0, firing)

    clock.current = at(10)
    assert await manager.alert_freeze_handler.freeze(incident, 'a', at(100))
    assert await manager.alert_freeze_handler.freeze(incident, 'b', at(100))
    assert incident.status == 'resolved'
    partial = deepcopy(firing)
    partial['alerts'][1]['status'] = 'resolved'
    await webhook(manager, clock, 20, partial)
    await webhook(manager, clock, 30, firing)
    assert incident.status == 'resolved'

    expected_templates = [
        incident_notifications_status_update['slack'],
        incident_notifications_partial_resolved['slack'],
        incident_notifications_new_firing['slack'],
    ] if messaging_enabled else []
    assert [call.args[0] for call in app.notification_template.call_args_list] == expected_templates
    assert app._post_notification.await_count == len(expected_templates)

    # A whole-incident freeze preserves its usual suppression of thread notifications.
    await app.apply_time_freeze(incident, at(90), manager.queue, source=FreezeSource.TIME)
    await webhook(manager, clock, 40, partial)
    assert app._post_notification.await_count == len(expected_templates)
    assert not incident.assigned_user_id
    assert 'Error handling queue item' not in caplog.text
