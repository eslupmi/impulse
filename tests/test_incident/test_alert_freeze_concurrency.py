"""Exercise alert and legacy incident actions during asynchronous queue work."""

import asyncio
import socket
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from httpx import ASGITransport, AsyncClient
from uvicorn import Config, Server

from app.config.validation import InhibitRule
from app.im.chain.chain import Chain
from app.im.users import UserManager
from app.incident.freeze import FreezeSource
from app.incident.incident import Incident
from app.maintenance.models import MaintenanceWindow
from app.queue.constants import QueueItemType
from app.webhook import Webhook
from tests.test_incident.test_alert_freeze_integration import (
    alert_payload,
    api_app,
    at,
    drain,
    schedule,
    webhook,
)
from tests.test_incident.test_alert_freeze_integration import (
    runtime as runtime,
)

pytestmark = pytest.mark.asyncio


@asynccontextmanager
async def loopback_api(app):
    server = Server(Config(app, lifespan='off', log_level='warning', timeout_graceful_shutdown=1))
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(2):
                while not server.started:
                    await asyncio.sleep(0.01)
            yield f'http://127.0.0.1:{listener.getsockname()[1]}'
        finally:
            server.should_exit = True
            await asyncio.wait_for(serving, timeout=3)


def configure_webhook_chain(app):
    app.chains['on-call'] = Chain('on-call', [{'wait': '1m'}, {'webhook': 'callback'}])
    app.notification_template = Mock()
    app.notification_header = Mock()
    app._post_notification = AsyncMock()
    app._users_config = app.user_groups = app.groups = app.webhooks = {}


async def test_chain_webhook_can_freeze_its_own_alert(runtime):
    manager, clock, _ = runtime
    configure_webhook_chain(manager.application)
    incident = await webhook(manager, clock, 0, alert_payload('Target', 'warning', 'a'))
    path = f'/api/incidents/{incident.uniq_id}/alerts/a/freeze'

    async with loopback_api(api_app(manager)) as address:
        manager.step_handler.webhooks['callback'] = Webhook(f'{address}{path}', json_payload={'until': at(100).isoformat()})
        await asyncio.wait_for(drain(manager, clock, 60), timeout=1)

    assert incident.status == 'resolved'
    assert incident.get_frozen_alert('a')['frozen_until'] == at(100)
    assert incident.chain_steps[0]['done']
    assert incident.chain_steps[0]['result'] == 200


async def test_finishing_old_webhook_does_not_complete_released_chain(runtime):
    manager, clock, _ = runtime
    app = manager.application
    configure_webhook_chain(app)
    app.users = UserManager()
    app._assign_from_api = AsyncMock(return_value=SimpleNamespace(username='alice', full_name='Alice'))
    app.post_assignment_notification = AsyncMock()
    app.post_unassignment_notification = AsyncMock()

    started = asyncio.Event()
    finish = asyncio.Event()

    async def slow_push(_):
        started.set()
        await finish.wait()
        return ('ok', 200)

    manager.step_handler.webhooks['callback'] = SimpleNamespace(push=slow_push)
    incident = await webhook(manager, clock, 0, alert_payload('Target', 'warning', 'a'))
    previous_step = incident.chain_steps[0]
    api = api_app(manager)
    api.state.queue = manager.queue
    worker = asyncio.create_task(drain(manager, clock, 60))
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        async with AsyncClient(transport=ASGITransport(app=api), base_url='http://test') as client:
            path = f'/api/incidents/{incident.uniq_id}'
            assert (await client.post(f'{path}/assign', json={'user_id': 'U1'})).status_code == 200
            assert (await asyncio.wait_for(
                client.post(f'{path}/alerts/a/freeze', json={'until': at(100).isoformat()}), timeout=1,
            )).status_code == 200
            assert (await client.post('/release', json={'uniq_id': incident.uniq_id})).status_code == 200
            assert (await client.post(f'{path}/alerts/a/unfreeze')).status_code == 200
    finally:
        finish.set()
        await worker

    assert incident.status == 'firing'
    assert incident.chain_steps[0] is not previous_step
    assert not incident.chain_steps[0]['done']
    assert [item.datetime for item in schedule(manager, incident, QueueItemType.CHAIN_STEP)] == [at(120)]


async def test_alert_freeze_runs_while_another_incident_is_waiting_for_provider(runtime):
    manager, clock, _ = runtime
    existing = await webhook(manager, clock, 0, alert_payload('Existing', 'warning', 'a'))
    entered = asyncio.Event()
    finish = asyncio.Event()

    async def slow_create(*_):
        entered.set()
        await finish.wait()
        return '234.567'

    manager.application.create_incident_message.side_effect = slow_create
    creating = asyncio.create_task(webhook(manager, clock, 10, alert_payload('Unrelated', 'warning', 'b')))
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        async with AsyncClient(transport=ASGITransport(app=api_app(manager)), base_url='http://test') as client:
            response = await asyncio.wait_for(
                client.post(
                    f'/api/incidents/{existing.uniq_id}/alerts/a/freeze',
                    json={'until': at(100).isoformat()},
                ),
                timeout=1,
            )
        assert response.status_code == 200
        assert existing.status == 'resolved'
        assert not creating.done()
    finally:
        finish.set()
        await creating


async def test_lost_primary_does_not_register_incident_after_provider_returns(runtime):
    manager, clock, _ = runtime
    ownership = True
    manager.check_owned = lambda: ownership
    entered = asyncio.Event()
    finish = asyncio.Event()

    async def slow_create(*_):
        entered.set()
        await finish.wait()
        return '234.567'

    manager.application.create_incident_message.side_effect = slow_create
    payload = alert_payload('Target', 'warning', 'a')
    await manager.queue.put(at(0), QueueItemType.ALERT, data=payload)
    clock.current = at(0)
    worker = asyncio.create_task(manager.queue_handle_once())
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        ownership = False
    finally:
        finish.set()
        await worker

    assert manager.incidents.get(payload) is None
    assert not manager.queue.items


async def test_cancelling_thaw_presentation_keeps_state_consistent(runtime):
    manager, clock, windows = runtime
    manager.inhibition_manager.reload_rules([
        InhibitRule(
            source_matchers=['severity = "critical"'],
            target_matchers=[f'severity = "{severity}"'],
            equal=['service'],
        )
        for severity in ('warning', 'info')
    ])
    target_a = await webhook(manager, clock, 0, alert_payload('Target A', 'warning', 'a'))
    target_b = await webhook(manager, clock, 0, alert_payload('Target B', 'info', 'b'))
    source = await webhook(manager, clock, 10, alert_payload('Source', 'critical', 'source'))
    clock.current = at(20)
    assert await manager.alert_freeze_handler.freeze(source, 'source', at(100))
    assert target_a.parents == target_b.parents == []
    windows.append(MaintenanceWindow(at(25), at(80), ['severity = "critical"']))

    entered = asyncio.Event()
    finish = asyncio.Event()

    async def slow_edit(incident):
        if incident is target_a:
            entered.set()
            await finish.wait()

    manager.application.update_incident_message.side_effect = slow_edit
    clock.current = at(30)
    async with AsyncClient(transport=ASGITransport(app=api_app(manager)), base_url='http://test') as client:
        path = f'/api/incidents/{source.uniq_id}/alerts/source/unfreeze'
        response = await asyncio.wait_for(client.post(path), timeout=1)
        assert response.status_code == 200
        assert not entered.is_set()

        worker = asyncio.create_task(drain(manager, clock, 30))
        try:
            await asyncio.wait_for(entered.wait(), timeout=2)
        finally:
            worker.cancel()
            with pytest.raises(asyncio.CancelledError):
                await worker
            finish.set()

        assert Incident.load(source.get_current_filename(), source.config).status == 'firing'
        assert target_a.parents == target_b.parents == [source.uniq_id]
        assert set(source.childs) == {target_a.uniq_id, target_b.uniq_id}
        assert source.frozen_by_maintenance
        assert source.frozen_until == at(80)
        assert [(item.datetime, item.data) for item in schedule(manager, source, QueueItemType.UNFREEZE)] == [
            (at(80), FreezeSource.MAINTENANCE.value),
        ]
        assert not schedule(manager, source, QueueItemType.UNFREEZE_ALERT)
        assert not schedule(manager, source, QueueItemType.CHAIN_STEP)
        assert not schedule(manager, target_a, QueueItemType.CHAIN_STEP)
        assert not schedule(manager, target_b, QueueItemType.CHAIN_STEP)
        assert (await client.post(path)).status_code == 409


async def test_alert_api_updates_message_in_order_without_waiting_for_provider(runtime):
    manager, clock, _ = runtime
    incident = await webhook(manager, clock, 0, alert_payload('Target', 'warning', 'a'))
    entered = asyncio.Event()
    finish = asyncio.Event()
    applied = []

    async def slow_update(_, status, *_args, **_kwargs):
        if status == 'resolved':
            entered.set()
            await finish.wait()
        applied.append(status)

    manager.application.update.side_effect = slow_update
    clock.current = at(10)
    async with AsyncClient(transport=ASGITransport(app=api_app(manager)), base_url='http://test') as client:
        path = f'/api/incidents/{incident.uniq_id}/alerts/a'
        response = await asyncio.wait_for(client.post(f'{path}/freeze', json={'until': at(100).isoformat()}), timeout=1)
        assert response.status_code == 200
        assert incident.status == 'resolved'
        assert not entered.is_set()

        worker = asyncio.create_task(drain(manager, clock, 10))
        try:
            await asyncio.wait_for(entered.wait(), timeout=2)
            response = await asyncio.wait_for(client.post(f'{path}/unfreeze'), timeout=1)
            assert response.status_code == 200
            assert incident.status == 'firing'
            assert not applied
        finally:
            finish.set()
            await worker

    assert applied == ['resolved', 'firing']


class ObservableLock(asyncio.Lock):
    def __init__(self):
        super().__init__()
        self.waiting = asyncio.Event()

    async def acquire(self):
        if self.locked():
            self.waiting.set()
        return await super().acquire()


@pytest.mark.parametrize('operation', ['freeze', 'unfreeze'])
async def test_cancel_during_queue_lock_wait_preserves_snapshot_and_can_retry(runtime, operation):
    manager, clock, _ = runtime
    incident = await webhook(manager, clock, 0, alert_payload('Target', 'warning', 'a'))
    path = f'/api/incidents/{incident.uniq_id}/alerts/a/{operation}'
    body = {'until': at(100).isoformat()} if operation == 'freeze' else None
    if operation == 'unfreeze':
        clock.current = at(10)
        assert await manager.alert_freeze_handler.freeze(incident, 'a', at(100))
    clock.current = at(20)
    before = Incident.load(incident.get_current_filename(), incident.config).serialize()
    before_queue = manager.queue.items.copy()
    lock = manager.queue._lock = ObservableLock()

    async with AsyncClient(transport=ASGITransport(app=api_app(manager)), base_url='http://test') as client:
        async with lock:
            request = asyncio.create_task(client.post(path, json=body))
            try:
                await asyncio.wait_for(lock.waiting.wait(), timeout=2)
            finally:
                request.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await request

        assert incident.serialize() == before
        assert Incident.load(incident.get_current_filename(), incident.config).serialize() == before
        assert manager.queue.items == before_queue
        assert (await client.post(path, json=body)).status_code == 200

    assert [item.datetime for item in schedule(manager, incident, QueueItemType.UPDATE_STATUS)] == [at(300)]
    if operation == 'freeze':
        assert incident.status == 'resolved'
        assert not schedule(manager, incident, QueueItemType.CHAIN_STEP)
        assert [item.datetime for item in schedule(manager, incident, QueueItemType.UNFREEZE_ALERT)] == [at(100)]
        await drain(manager, clock, 100)
        assert incident.status == 'firing'
    else:
        assert incident.status == 'firing'
        assert not schedule(manager, incident, QueueItemType.UNFREEZE_ALERT)
        assert [item.datetime for item in schedule(manager, incident, QueueItemType.CHAIN_STEP)] == [at(70)]
    assert not incident.frozen_alerts


@pytest.mark.parametrize('action', ['assign', 'freeze'])
async def test_legacy_action_rechecks_inhibition_after_provider_lookup(runtime, action):
    manager, clock, _ = runtime
    target = await webhook(manager, clock, 0, alert_payload('Target', 'warning', 'target'))
    manager.application.provider.descriptor.messaging_enabled = True
    manager.application.users = UserManager()
    manager.application.post_assignment_notification = AsyncMock()
    manager.application.post_freeze_notification = AsyncMock()
    entered = asyncio.Event()
    finish = asyncio.Event()

    async def slow_lookup(_):
        entered.set()
        await finish.wait()
        return SimpleNamespace(username='alice', full_name='Alice')

    manager.application._assign_from_api = slow_lookup
    auth = Mock(
        session_cookie_name='session',
        get_current_user=Mock(return_value={'authenticated': True, 'user': {'id': 'U1'}}),
    )
    app = api_app(manager, auth)
    app.state.queue = manager.queue
    body = {'user_id': 'U1'} if action == 'assign' else {'until': at(150).isoformat()}
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        request = asyncio.create_task(client.post(f'/api/incidents/{target.uniq_id}/{action}', json=body))
        try:
            await asyncio.wait_for(entered.wait(), timeout=2)
            source = await asyncio.wait_for(
                webhook(manager, clock, 10, alert_payload('Source', 'critical', 'source')),
                timeout=1,
            )
            assert target.parents == [source.uniq_id]
        finally:
            finish.set()
            response = await request

    assert response.status_code == 409
    assert not target.assigned_user_id
    assert target.frozen_until is None
    assert not schedule(manager, target, QueueItemType.UNFREEZE)
