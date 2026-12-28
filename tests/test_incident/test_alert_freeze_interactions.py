import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.config.validation import InhibitRule
from app.im.application import Application
from app.im.template import (
    incident_notifications_new_firing,
    incident_notifications_partial_resolved,
    incident_notifications_status_update,
)
from app.incident.freeze import FreezeSource
from app.incident.incident import Incident, IncidentConfig
from app.incident.incidents import Incidents
from app.inhibition.manager import InhibitionManager
from app.maintenance.manager import MaintenanceManager
from app.queue.constants import QueueItemType
from app.queue.manager import AsyncQueueManager
from app.queue.queue import AsyncQueue


def at(seconds):
    return datetime(2026, 12, 12, tzinfo=UTC) + timedelta(seconds=seconds)


def payload(name, severity, **statuses):
    return {
        'status': 'firing' if 'firing' in statuses.values() else 'resolved',
        'groupLabels': {'alertname': name},
        'commonLabels': {'alertname': name, 'severity': severity},
        'commonAnnotations': {},
        'alerts': [
            {'status': status, 'fingerprint': fingerprint, 'labels': {'instance': fingerprint}}
            for fingerprint, status in statuses.items()
        ],
    }


@pytest.fixture
def clock(monkeypatch):
    class Clock(datetime):
        current = at(0)

        @classmethod
        def now(cls, tz=None):
            return cls.current if tz is not None else cls.current.replace(tzinfo=None)

    for module in ('app.incident.incident', 'app.queue.queue', 'app.queue.handlers.alert_handler',
                   'app.queue.handlers.alert_freeze_handler'):
        monkeypatch.setattr(f'{module}.datetime', Clock)
    return Clock


@pytest.fixture
def runtime(monkeypatch, clock):
    config = SimpleNamespace(channel_manager=Mock(get_channel_name_by_id=Mock(return_value=None)), incident=SimpleNamespace(
        timeouts={'firing': '5m', 'unknown': '5m', 'resolved': '10m', 'closed': '1h'},
        notifications=SimpleNamespace(new_firing=False, partial_resolved=False, status_update=False),
    ))
    for module in ('app.incident.incident', 'app.queue.handlers.alert_handler', 'app.im.application'):
        monkeypatch.setattr(f'{module}.get_config', lambda: config)
    monkeypatch.setattr(Incident, 'dump', Mock())

    application = Mock()
    application.type = 'slack'
    application._users_config = {}
    application.provider.descriptor.messaging_enabled = True
    application.provider.descriptor.refresh_inhibition_source = False
    application.chains = {'on-call': SimpleNamespace(steps=[{'wait': '2m'}, {'user': 'alice'}])}
    application.update = AsyncMock()
    application.update_incident_message = AsyncMock()
    application.notify = AsyncMock()
    application._post_notification = AsyncMock()
    application.post_assignment_notification = AsyncMock()
    application.post_unassignment_notification = AsyncMock()
    route = Mock()
    route.get_route.return_value = ('channel', 'on-call')

    queue = AsyncQueue()
    incidents = Incidents([])
    inhibition = InhibitionManager(
        [
            InhibitRule(source_matchers=['severity="critical"'], target_matchers=[f'severity="{severity}"'], equal=[])
            for severity in ('warning', 'info')
        ],
        incidents, application, queue,
    )
    maintenance = MaintenanceManager(
        SimpleNamespace(windows_list=list), incidents, application, queue, now=lambda: clock.now(UTC),
    )
    inhibition.attach_maintenance_manager(maintenance)
    return AsyncQueueManager(queue, application, incidents, {}, route, inhibition, maintenance), config


def add_incident(manager, name, severity, **statuses):
    body = payload(name, severity, **statuses)
    incident = Incident(
        payload=body, status=body['status'], channel_id='channel',
        config=IncidentConfig('slack', 'https://slack.test', 'team'),
        status_update_datetime=at(300), updated=at(0), chain_enabled=True,
        assigned_user_id='', assigned_user='', assigned_fullname='', messenger_type='slack',
    )
    incident.ts = name
    manager.incidents.add(incident)
    return incident


def pending_steps(manager, incident):
    return [item.datetime for item in manager.queue.items
            if item.type == QueueItemType.CHAIN_STEP and item.uniq_id == incident.uniq_id]


@pytest.mark.asyncio
async def test_freeze_pauses_chain_and_releases_every_child_before_refresh(runtime, clock):
    manager, _ = runtime
    source = add_incident(manager, 'source', 'critical', a='firing')
    targets = [
        add_incident(manager, 'first', 'warning', first='firing'),
        add_incident(manager, 'second', 'info', second='firing'),
    ]
    for incident in (*targets, source):
        await manager.inhibition_manager.process_incident(incident)
    assert all(target.parents == [source.uniq_id] for target in targets)
    source.chain_put(0, 10, 'user', 'alice')
    await manager.queue.recreate(source.status, source.uniq_id, source.get_chain())
    assert pending_steps(manager, source) == [at(10)]

    editing = asyncio.Event()
    continue_edit = asyncio.Event()

    async def refresh(incident):
        if incident in targets and not editing.is_set():
            editing.set()
            await continue_edit.wait()

    manager.application.update_incident_message.side_effect = refresh
    clock.current = at(10)
    freezing = asyncio.create_task(manager.alert_freeze_handler.freeze(source, 'a', at(200)))
    try:
        await asyncio.wait_for(editing.wait(), timeout=2)
        assert source.status == 'resolved'
        assert source.childs == []
        assert all(not target.is_frozen for target in targets)
        assert pending_steps(manager, source) == []
        await manager.handle_step(source.uniq_id, 0)  # A queue item taken before the pause.
        manager.application.notify.assert_not_awaited()

        clock.current = at(20)
        await manager.handle_alert(payload('source', 'critical', a='firing', fresh='firing'))
        assert source.status == 'firing'
        assert all(target.parents == [source.uniq_id] for target in targets)
    finally:
        continue_edit.set()
        assert await freezing

    assert set(source.childs) == {target.uniq_id for target in targets}
    assert all(target.parents == [source.uniq_id] for target in targets)


@pytest.mark.asyncio
async def test_provider_failure_does_not_interrupt_child_release(runtime, clock):
    manager, _ = runtime
    source = add_incident(manager, 'source', 'critical', a='firing')
    one = add_incident(manager, 'first', 'warning', b='firing')
    two = add_incident(manager, 'second', 'info', c='firing')
    for incident in (one, two, source):
        await manager.inhibition_manager.process_incident(incident)

    manager.application.update_incident_message.reset_mock(side_effect=True)
    manager.application.update_incident_message.side_effect = [RuntimeError('provider unavailable'), None]
    clock.current = at(10)
    assert await manager.alert_freeze_handler.freeze(source, 'a', at(200))

    assert source.status == 'resolved'
    assert source.childs == []
    assert one.parents == two.parents == []
    assert manager.application.update_incident_message.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('step_type', ['user', 'webhook'])
async def test_step_result_is_not_written_into_a_released_chain(runtime, clock, step_type):
    manager, _ = runtime
    app = manager.application
    incident = add_incident(manager, 'source', 'normal', a='firing')
    incident.chain_put(0, 0, step_type, 'old')
    original = incident.chain_steps[0]
    started = asyncio.Event()
    finish = asyncio.Event()

    async def wait_for_response(*_):
        started.set()
        await finish.wait()
        return ('ok', 204) if step_type == 'webhook' else 204

    if step_type == 'webhook':
        manager.step_handler.webhooks['old'] = SimpleNamespace(push=wait_for_response)
    else:
        app.notify.side_effect = wait_for_response

    async def set_assignee(item, user_id, dump, ui_user=None):
        item.assigned_user_id = user_id
        return True

    app.fetch_and_assign_user_name = set_assignee
    step = asyncio.create_task(manager.handle_step(incident.uniq_id, 0))
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        clock.current = at(10)
        assert await Application.handle_ui_assignment(app, incident, 'U1', manager.queue)
        assert await manager.alert_freeze_handler.freeze(incident, 'a', at(200))
        await Application.handle_ui_release(app, incident)
        clock.current = at(20)
        assert await manager.alert_freeze_handler.unfreeze(incident, 'a')
        assert pending_steps(manager, incident) == [at(140)]
    finally:
        finish.set()
        await step

    replacement, = incident.chain_steps
    assert replacement is not original
    assert not replacement['done']
    assert replacement['result'] is None
    if step_type == 'webhook':
        app._post_notification.assert_not_awaited()


@pytest.mark.asyncio
async def test_alert_freeze_preserves_pending_chain_time(runtime, clock):
    manager, _ = runtime
    incident = add_incident(manager, 'source', 'normal', a='firing', b='firing')
    incident.chain_put(0, 0, 'user', 'already notified')
    incident.chain_update(0, done=True, result=200)
    incident.chain_put(1, 120, 'user', 'next')
    await manager.queue.recreate(incident.status, incident.uniq_id, incident.get_chain())

    clock.current = at(20)
    assert await manager.alert_freeze_handler.freeze(incident, 'a', at(250))
    assert incident.status == 'firing'
    assert pending_steps(manager, incident) == [at(120)]

    clock.current = at(40)
    assert await manager.alert_freeze_handler.freeze(incident, 'b', at(250))
    assert incident.chain_active_seconds == 40
    assert pending_steps(manager, incident) == []

    clock.current = at(60)
    assert await manager.alert_freeze_handler.unfreeze(incident, 'a')
    assert pending_steps(manager, incident) == [at(140)]

    clock.current = at(70)
    assert await manager.alert_freeze_handler.freeze(incident, 'a', at(250))
    assert incident.chain_active_seconds == 50

    clock.current = at(90)
    assert await manager.alert_freeze_handler.unfreeze(incident, 'a')
    assert incident.chain_steps[0]['done']
    assert pending_steps(manager, incident) == [at(160)]


@pytest.mark.asyncio
async def test_ordinary_resolution_then_refiring_keeps_chain_time(runtime, clock):
    manager, _ = runtime
    incident = add_incident(manager, 'source', 'normal', a='firing')
    incident.chain_put(0, 120, 'user', 'alice')
    await manager.queue.recreate(incident.status, incident.uniq_id, incident.get_chain())

    clock.current = at(20)
    await manager.handle_alert(payload('source', 'normal', a='resolved'))
    assert incident.chain_active_seconds == 20
    assert pending_steps(manager, incident) == []

    clock.current = at(40)
    await manager.handle_alert(payload('source', 'normal', a='firing'))
    assert pending_steps(manager, incident) == [at(140)]


@pytest.mark.asyncio
async def test_overlapping_inhibition_does_not_accumulate_elapsed_twice(runtime, clock):
    manager, _ = runtime
    target = add_incident(manager, 'target', 'warning', a='firing')
    source = add_incident(manager, 'source', 'critical', b='firing')
    target.chain_put(0, 120, 'user', 'alice')
    await manager.queue.recreate(target.status, target.uniq_id, target.get_chain())
    await manager.inhibition_manager.process_incident(target)

    clock.current = at(20)
    await manager.inhibition_manager.process_incident(source)
    assert target.chain_active_seconds == 20

    clock.current = at(40)
    assert await manager.alert_freeze_handler.freeze(target, 'a', at(200))
    assert target.status == 'resolved'
    assert target.chain_active_seconds == 20

    clock.current = at(60)
    assert await manager.alert_freeze_handler.unfreeze(target, 'a')
    assert target.is_frozen
    assert pending_steps(manager, target) == []

    clock.current = at(70)
    await manager.handle_alert(payload('source', 'critical', b='resolved'))
    assert not target.is_frozen
    assert pending_steps(manager, target) == [at(170)]


@pytest.mark.asyncio
async def test_manual_freeze_after_last_alert_does_not_accrue_paused_time(runtime, clock):
    manager, _ = runtime
    incident = add_incident(manager, 'target', 'normal', a='firing')
    incident.chain_put(0, 120, 'user', 'alice')
    await manager.queue.recreate(incident.status, incident.uniq_id, incident.get_chain())

    clock.current = at(5)
    assert await manager.alert_freeze_handler.freeze(incident, 'a', at(200))
    assert incident.chain_active_seconds == 5

    clock.current = at(10)
    await Application.apply_time_freeze(manager.application, incident, at(150), manager.queue, FreezeSource.TIME)
    assert incident.chain_active_seconds == 5


@pytest.mark.asyncio
@pytest.mark.parametrize('messaging_enabled', [True, False])
async def test_webhook_notifications_follow_raw_alerts_and_effective_status(runtime, clock, monkeypatch, messaging_enabled):
    manager, config = runtime
    app = manager.application
    app.provider.descriptor.messaging_enabled = messaging_enabled
    app.type = 'slack' if messaging_enabled else 'none'
    app.update = Application.update.__get__(app)
    # update_incident_message reports False when the messenger has no messages.
    app.update_incident_message.return_value = messaging_enabled
    for templates, name in ((incident_notifications_status_update, 'status'),
                            (incident_notifications_partial_resolved, 'partial'),
                            (incident_notifications_new_firing, 'new')):
        monkeypatch.setitem(templates, 'slack', name)
    config.incident.notifications.new_firing = True
    config.incident.notifications.partial_resolved = True
    config.incident.notifications.status_update = True
    incident = add_incident(manager, 'target', 'normal', a='firing', b='firing')

    clock.current = at(10)
    assert await manager.alert_freeze_handler.freeze(incident, 'a', at(200))
    clock.current = at(20)
    await manager.handle_alert(payload('target', 'normal', a='firing', b='resolved'))
    assert incident.status == 'resolved'
    clock.current = at(30)
    await manager.handle_alert(payload('target', 'normal', a='firing', b='firing'))
    assert incident.status == 'firing'

    clock.current = at(40)
    assert await manager.alert_freeze_handler.freeze(incident, 'b', at(200))
    clock.current = at(50)
    await manager.handle_alert(payload('target', 'normal', a='resolved', b='firing'))
    clock.current = at(60)
    await manager.handle_alert(payload('target', 'normal', a='firing', b='firing'))
    assert incident.status == 'resolved'

    clock.current = at(70)
    await Application.apply_time_freeze(app, incident, at(150), manager.queue, FreezeSource.TIME)
    clock.current = at(80)
    await manager.handle_alert(payload('target', 'normal', a='resolved', b='firing'))
    assert incident.is_frozen
    assert not incident.assigned_user_id
    app.post_assignment_notification.assert_not_awaited()

    expected = ['status', 'partial', 'status', 'new', 'status', 'partial', 'new'] if messaging_enabled else []
    assert [call.args[0] for call in app.notification_template.call_args_list] == expected
    assert app._post_notification.await_count == len(expected)


@pytest.mark.asyncio
async def test_superseded_webhook_refresh_does_not_post_duplicate_status(runtime, clock):
    manager, _ = runtime
    app = manager.application
    source = add_incident(manager, 'source', 'critical', held='firing', other='firing')
    target = add_incident(manager, 'target', 'warning', child='firing')
    for incident in (target, source):
        await manager.inhibition_manager.process_incident(incident)
    clock.current = at(5)
    assert await manager.alert_freeze_handler.freeze(source, 'held', at(200))
    assert source.status == 'firing'

    editing = asyncio.Event()
    continue_edit = asyncio.Event()

    async def refresh(incident):
        if incident is target and not editing.is_set():
            editing.set()
            await continue_edit.wait()

    app.update_incident_message.side_effect = refresh
    clock.current = at(10)
    resolving = asyncio.create_task(
        manager.handle_alert(payload('source', 'critical', held='firing', other='resolved')),
    )
    try:
        await asyncio.wait_for(editing.wait(), timeout=2)
        assert source.status == 'resolved'
        assert not target.is_frozen

        clock.current = at(20)
        assert await manager.alert_freeze_handler.unfreeze(source, 'held')
        assert source.status == 'firing'
        assert target.parents == [source.uniq_id]
    finally:
        continue_edit.set()
        await resolving

    # The late webhook still refreshes the current body, while only the thaw posts a status update.
    assert [(call.args[1], call.args[3]) for call in app.update.await_args_list] == [
        ('firing', True), ('firing', False),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize('thaw_during_registration', [False, True])
async def test_initial_registration_observes_alert_pause_and_existing_chain(runtime, clock, thaw_during_registration):
    manager, config = runtime
    app = manager.application
    config.INCIDENT_ACTUAL_VERSION = 'v3.7.0'
    app.channels = {'channel': {'id': 'channel'}}
    app.url = app.public_url = 'https://slack.test'
    app.team = 'team'
    app.form_body_header_status_icons.return_value = ('body', 'header', 'icon')
    app.create_incident_message = AsyncMock(return_value='source-thread')
    target = add_incident(manager, 'target', 'warning', child='firing')
    await manager.inhibition_manager.process_incident(target)

    editing = asyncio.Event()
    continue_edit = asyncio.Event()

    async def refresh(incident):
        if incident is target and not editing.is_set():
            editing.set()
            await continue_edit.wait()

    app.update_incident_message.side_effect = refresh
    body = payload('source', 'critical', held='firing')
    creation = asyncio.create_task(manager.handle_alert(body))
    try:
        await asyncio.wait_for(editing.wait(), timeout=2)
        source = manager.incidents.get(body)
        assert source is not None
        clock.current = at(5)
        assert await manager.alert_freeze_handler.freeze(source, 'held', at(200))
        assert source.status == 'resolved'

        if thaw_during_registration:
            clock.current = at(10)
            assert await manager.alert_freeze_handler.unfreeze(source, 'held')
            [step] = source.chain_steps
            assert pending_steps(manager, source) == [at(130)]
        clock.current = at(20)
    finally:
        continue_edit.set()
        await creation

    assert [item.datetime for item in manager.queue.items
            if item.uniq_id == source.uniq_id and item.type == QueueItemType.UPDATE_STATUS] == [at(300)]
    if thaw_during_registration:
        assert source.status == 'firing'
        assert source.chain_steps[0] is step
        assert pending_steps(manager, source) == [at(130)]
    else:
        assert source.status == 'resolved'
        assert pending_steps(manager, source) == []
        assert await manager.alert_freeze_handler.unfreeze(source, 'held')
        assert pending_steps(manager, source) == [at(140)]
