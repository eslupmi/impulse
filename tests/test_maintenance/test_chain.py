from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.im.application import Application
from app.im.users import ProfileUser, UserManager
from app.incident.freeze import FreezeSource
from app.incident.incident import Incident, remove_freeze_source
from app.incident.incidents import Incidents
from app.inhibition.manager import InhibitionManager
from app.maintenance.manager import MaintenanceManager
from app.maintenance.models import MaintenanceWindow
from app.queue.constants import QueueItemType
from app.queue.manager import AsyncQueueManager
from app.queue.queue import AsyncQueue
from app.storage import FileStorage
from messenger_api import ProviderDescriptor
from tests.utils import create_alert_payload, create_mock_config, create_mock_route

pytestmark = pytest.mark.asyncio


def at(seconds):
    return datetime(2026, 6, 9, tzinfo=UTC) + timedelta(seconds=seconds)


@pytest.fixture
def clock(monkeypatch):
    class Clock(datetime):
        current = at(0)

        @classmethod
        def now(cls, tz=None):
            return cls.current

    for module in ('app.incident.incident', 'app.queue.queue', 'app.queue.handlers.alert_handler',
                   'app.queue.handlers.status_update_handler'):
        monkeypatch.setattr(f'{module}.datetime', Clock)
    return Clock


@pytest.fixture
def runtime(monkeypatch, tmp_path, clock):
    config = create_mock_config(incidents_path=str(tmp_path))
    monkeypatch.setattr('app.queue.handlers.alert_handler.get_config', lambda: config)
    monkeypatch.setattr('app.incident.incident.get_config', lambda: config)
    monkeypatch.setattr('app.incident.incident.get_environment_config', lambda: config)
    monkeypatch.setattr('app.incident.incident.get_storage', FileStorage)
    monkeypatch.setattr('app.incident.incident.incident_ws.update_row', AsyncMock())

    chain = SimpleNamespace(steps=[{'user': 'first'}, {'wait': '2m'}, {'user': 'second'}])
    app = Application.__new__(Application)
    app.type, app.url, app.team = 'slack', 'https://test.slack.com', 'team'
    app.public_url = app.url
    app.provider = SimpleNamespace(descriptor=ProviderDescriptor('test'))
    app.channels = {'test-channel': {'id': 'C1'}}
    app.chains = {'test-chain': chain}
    app.form_body_header_status_icons = lambda incident: ('body', 'header', 'icon')
    app.create_incident_message = AsyncMock(return_value='thread')
    app.update_incident_message = AsyncMock()
    app.update = AsyncMock()
    app.notify = AsyncMock(return_value=200)
    windows = []
    incidents = Incidents([])
    queue = AsyncQueue()
    inhibition = InhibitionManager([], incidents, app, queue)
    maintenance = MaintenanceManager(SimpleNamespace(windows_list=lambda: windows), incidents, app, queue,
                                     now=lambda: clock.current)
    inhibition.attach_maintenance_manager(maintenance)
    return AsyncQueueManager(queue, app, incidents, {}, create_mock_route(), inhibition, maintenance), windows


def window(end=90):
    return MaintenanceWindow(at(0), at(end), ['alertname="TestAlert"'])


def scheduled(queue, item_type=QueueItemType.CHAIN_STEP):
    return [item.datetime for item in queue.items if item.type == item_type]


async def test_end_now_resumes_only_pending_steps(runtime, clock):
    manager, windows = runtime
    alert = create_alert_payload()
    await manager.handle_alert(alert)
    incident = manager.incidents.get(alert)
    await manager.queue_handle_once()
    assert incident.chain_steps[0]['done']

    clock.current = at(20)
    windows.append(window())
    await manager.handle_maintenance_start(windows[0].id)
    assert not scheduled(manager.queue)
    assert incident.status == 'firing'
    assert incident.chain_active_seconds == 20

    clock.current = at(40)
    active = windows[0]
    existing = dict(id=active.id, start=active.starts_at.isoformat(), end=active.ends_at.isoformat(),
                    matchers=active.matchers)
    active.ends_at = clock.current
    await manager.maintenance_manager.apply_save_side_effects(
        [existing], [dict(existing, end=clock.current.isoformat())], [],
    )
    assert not incident.is_frozen
    assert scheduled(manager.queue) == [at(140)]
    assert not scheduled(manager.queue, QueueItemType.UNFREEZE)
    assert scheduled(manager.queue, QueueItemType.UPDATE_STATUS) == [at(3600)]
    await manager.queue_handle_once()  # status check
    clock.current = at(140)
    await manager.queue_handle_once()
    assert [call.args[1]['value'] for call in manager.application.notify.await_args_list] == ['first', 'second']


@pytest.mark.parametrize('restart_at', [45, 90])
async def test_created_during_maintenance_resumes_saved_chain_after_restart(runtime, clock, restart_at):
    manager, windows = runtime
    windows.append(window())
    alert = create_alert_payload()
    await manager.handle_alert(alert)
    incident = manager.incidents.get(alert)
    assert incident.frozen_by_maintenance
    assert not scheduled(manager.queue)

    clock.current = at(restart_at)
    manager.application.chains.clear()
    restored = Incident.load(incident.get_current_filename(), incident.config)
    incidents = Incidents([restored])
    queue = await AsyncQueue.recreate_queue(incidents)
    maintenance = MaintenanceManager(manager.maintenance_manager.store, incidents, manager.application, queue,
                                     now=lambda: clock.current)
    await maintenance.reconcile_all()
    if restart_at < 90:
        assert not scheduled(queue)
        clock.current = at(90)
        restarted = AsyncQueueManager(queue, manager.application, incidents, {}, create_mock_route(),
                                      InhibitionManager([], incidents, manager.application, queue), maintenance)
        await restarted.queue_handle_once()  # scheduled maintenance expiry
    assert scheduled(queue) == [at(90), at(210)]
    assert scheduled(queue, QueueItemType.UPDATE_STATUS) == [at(3600)]
    assert [step['value'] for step in restored.chain_steps] == ['first', 'second']


async def test_window_ends_while_creating_thread(runtime, clock):
    manager, windows = runtime
    windows.append(window())

    async def create_thread(*args):
        clock.current = at(91)
        return 'thread'

    manager.application.create_incident_message.side_effect = create_thread
    await manager.handle_alert(create_alert_payload())
    assert scheduled(manager.queue) == [at(91), at(211)]


async def test_end_now_during_initial_message_refresh(runtime, clock):
    manager, windows = runtime
    windows.append(window())

    async def refresh(incident):
        assert incident.frozen_by_maintenance
        clock.current = at(30)
        windows.clear()
        await manager.maintenance_manager.reconcile_incident(incident, update_message=False)

    manager.application.update_incident_message.side_effect = refresh
    await manager.handle_alert(create_alert_payload())
    assert scheduled(manager.queue) == [at(30), at(150)]
    assert scheduled(manager.queue, QueueItemType.UPDATE_STATUS) == [at(3600)]


@pytest.mark.parametrize('stop', ['freeze', 'take_it', 'disabled'])
async def test_maintenance_does_not_restart_stopped_chain(runtime, clock, stop):
    manager, windows = runtime
    alert = create_alert_payload()
    await manager.handle_alert(alert)
    incident = manager.incidents.get(alert)
    app = manager.application
    app.users = UserManager()
    app.users.add_user('U1', ProfileUser('alice', id_='U1', exists=True, username='alice'), 'alice')
    if stop == 'freeze':
        app.post_freeze_notification = AsyncMock()
        assert await app.handle_ui_freeze(incident, at(120), 'U1', manager.queue)
    elif stop == 'take_it':
        app._async_tasks = set()
        app.post_assignment_notification = AsyncMock()
        assert await app.handle_ui_assignment(incident, 'U1', manager.queue)
    else:
        incident.chain_enabled = False

    windows.append(window())
    await manager.maintenance_manager.reconcile_all()
    clock.current = at(90)
    await manager.queue_handle_once()
    if stop == 'freeze':
        assert incident.can_manual_unfreeze()
        await app.handle_ui_unfreeze(incident, manager.queue, 'U1')
    assert not incident.is_frozen
    assert not incident.chain_enabled
    assert not scheduled(manager.queue)
    assert incident.assigned_user_id == ('' if stop == 'disabled' else 'U1')


async def test_overlapping_windows_and_inhibition_resume_once(runtime, clock):
    manager, windows = runtime
    alert = create_alert_payload()
    windows.append(window())
    await manager.handle_alert(alert)
    incident = manager.incidents.get(alert)
    clock.current = at(10)
    windows.append(window(110))
    await manager.maintenance_manager.reconcile_all()
    await manager.handle_unfreeze(incident.uniq_id, FreezeSource.MAINTENANCE.value)
    assert not scheduled(manager.queue)
    assert scheduled(manager.queue, QueueItemType.UNFREEZE) == [at(110)]
    assert not any(event['type'] == 'chain' for event in incident.history)

    clock.current = at(20)
    incident.freeze_by_inhibition('parent')
    clock.current = at(110)
    await manager.queue_handle_once()
    assert incident.parents == ['parent']
    assert not scheduled(manager.queue)
    clock.current = at(130)
    await remove_freeze_source(incident, manager.queue, FreezeSource.PARENT, parent='parent')
    await manager.handle_unfreeze(incident.uniq_id, FreezeSource.MAINTENANCE.value)
    await manager.handle_alert(alert)
    assert scheduled(manager.queue) == [at(130), at(250)]
    assert [e['value'] for e in incident.history if e['type'] == 'chain'] == ['start']


async def test_resolved_during_maintenance_waits_for_refire(runtime, clock):
    manager, windows = runtime
    windows.append(window())
    alert = create_alert_payload()
    await manager.handle_alert(alert)
    incident = manager.incidents.get(alert)
    clock.current = at(30)
    await manager.handle_alert(create_alert_payload(status='resolved'))
    clock.current = at(90)
    await manager.queue_handle_once()
    assert incident.status == 'resolved'
    assert not incident.is_frozen
    assert not scheduled(manager.queue)
    assert scheduled(manager.queue, QueueItemType.UPDATE_STATUS) == [at(330)]

    clock.current = at(100)
    await manager.handle_alert(alert)
    assert scheduled(manager.queue) == [at(100), at(220)]


async def test_firing_timeout_during_maintenance_preserves_unknown_and_its_deadline(runtime, clock):
    manager, windows = runtime
    windows.append(window(3700))
    alert = create_alert_payload()
    await manager.handle_alert(alert)
    incident = manager.incidents.get(alert)
    clock.current = at(3600)
    await manager.queue_handle_once()  # firing timeout
    await manager.queue_handle_once()  # status check
    assert incident.status == 'unknown'
    assert incident.is_frozen
    assert not scheduled(manager.queue)

    clock.current = at(3700)
    await manager.queue_handle_once()
    assert incident.status == 'unknown'
    assert scheduled(manager.queue) == [at(3700), at(3820)]
    assert scheduled(manager.queue, QueueItemType.UPDATE_STATUS) == [at(5400)]
