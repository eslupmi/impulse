"""S3 ownership loss stops work; filesystem HA retains its legacy behavior."""
import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI, WebSocketDisconnect
from fastapi.testclient import TestClient
import pytest

from app.file_lock import FileLock
from app.lifespan import _maintain_primary
from app.middleware import StandbyMiddleware, is_standby_mode
from app.queue.constants import QueueItemType
from app.queue.manager import AsyncQueueManager
from app.queue.queue import AsyncQueue
from app.routes import create_router
from app.s3_lock import S3Lock


def test_expired_owner_blocks_requests_before_supervisor_runs():
    app = FastAPI()
    app.state.is_standby = False
    app.state.file_lock = Mock(spec=S3Lock, check_owned=Mock(return_value=False))
    app.add_middleware(StandbyMiddleware)

    @app.post('/work')
    def work():
        pytest.fail('Former primary accepted work')

    @app.get('/livez')
    def livez():
        return 'OK'

    assert is_standby_mode(app.state)
    with TestClient(app) as client:
        assert client.post('/work').status_code == 503
        assert client.get('/livez').status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize('cleanup_failed', [False, True])
async def test_ownership_loss_cancels_primary_work_and_releases_after_cleanup(cleanup_failed):
    app = FastAPI()
    shutdown = asyncio.Event()
    pending = asyncio.create_task(asyncio.Event().wait())
    app.state.is_standby = False
    app.state.runtime_tasks = {pending}
    cleanup_task = asyncio.get_running_loop().create_future()
    if cleanup_failed:
        cleanup_task.set_exception(RuntimeError('Session scan failed'))
    app.state.session_cleanup_task = cleanup_task
    queue_manager = Mock(stop_processing=AsyncMock())
    app.state.queue_manager = queue_manager
    messenger = SimpleNamespace(close=AsyncMock(), chains={}, _async_tasks=set(),
                                _user_scheduler=None, task_management_integration=None)
    app.state.messenger = messenger

    async def released():
        assert pending.cancelled()
        assert cleanup_task.done()
        assert cleanup_task.cancelled() is (not cleanup_failed)
        assert app.state.session_cleanup_task is None
        queue_manager.stop_processing.assert_awaited_once_with(cancel=True)
        messenger.close.assert_awaited_once()
        shutdown.set()

    lock = Mock(spec=S3Lock, check_owned=Mock(return_value=False), release_lock=AsyncMock(side_effect=released))
    with patch('app.lifespan.STATUS') as status:
        await asyncio.wait_for(_maintain_primary(shutdown, lock, app), timeout=2)
    assert app.state.is_standby
    assert app.state.queue_manager is None
    status.set.assert_called_with(0)


@pytest.mark.asyncio
async def test_shutdown_during_demotion_waits_for_session_cleanup_before_unlock():
    app = FastAPI()
    shutdown = asyncio.Event()
    started = asyncio.Event()
    draining = asyncio.Event()
    finish = asyncio.Event()
    drained = asyncio.Event()

    async def cleanup_sessions():
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            draining.set()
            await finish.wait()
            drained.set()

    cleanup_task = asyncio.create_task(cleanup_sessions())
    app.state.session_cleanup_task = cleanup_task
    app.state.is_standby = False
    pending = asyncio.create_task(asyncio.Event().wait())
    app.state.runtime_tasks = {pending}
    queue_manager = Mock(stop_processing=AsyncMock())
    app.state.queue_manager = queue_manager
    messenger = SimpleNamespace(close=AsyncMock(), chains={}, _async_tasks=set(),
                                _user_scheduler=None, task_management_integration=None)
    app.state.messenger = messenger

    async def release_lock():
        assert drained.is_set()
        assert pending.cancelled()
        messenger.close.assert_awaited_once()

    lock = Mock(spec=S3Lock, check_owned=Mock(return_value=False),
                release_lock=AsyncMock(side_effect=release_lock))
    await started.wait()
    supervisor = asyncio.create_task(_maintain_primary(shutdown, lock, app))
    try:
        await asyncio.wait_for(draining.wait(), timeout=1)
        queue_manager.stop_processing.assert_awaited_once_with(cancel=True)
        assert pending.cancelling()
        shutdown.set()
        supervisor.cancel()
        done, _ = await asyncio.wait({supervisor}, timeout=0.01)
        assert not done
        assert not cleanup_task.done()
        lock.release_lock.assert_not_awaited()
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(supervisor, timeout=1)
        assert drained.is_set()
        lock.release_lock.assert_awaited_once()
        assert cleanup_task.cancelled()
        assert app.state.session_cleanup_task is None
    finally:
        shutdown.set()
        finish.set()
        pending.cancel()
        await asyncio.gather(supervisor, cleanup_task, pending, return_exceptions=True)


@pytest.mark.asyncio
async def test_force_stop_cancels_inflight_queue_handler():
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def handler():
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    manager = AsyncQueueManager.__new__(AsyncQueueManager)
    manager._running = True
    manager._task = asyncio.create_task(handler())
    await started.wait()
    await asyncio.wait_for(manager.stop_processing(cancel=True), timeout=1)
    assert stopped.is_set()
    assert manager._task is None


@pytest.mark.asyncio
async def test_expired_owner_does_not_dequeue_work():
    manager = AsyncQueueManager.__new__(AsyncQueueManager)
    manager.check_owned = lambda: False
    manager.queue = Mock(get_next_ready_item=AsyncMock())
    await manager.queue_handle_once()
    manager.queue.get_next_ready_item.assert_not_awaited()


@pytest.mark.asyncio
async def test_ownership_loss_while_waiting_for_queue_lock_does_not_start_handler():
    manager = AsyncQueueManager.__new__(AsyncQueueManager)
    manager.queue = AsyncQueue()
    manager.mutation_lock = asyncio.Lock()
    manager.check_owned = Mock(return_value=True)
    manager.handle_alert = AsyncMock()
    await manager.queue.put_first(datetime.now(UTC), QueueItemType.ALERT, data={'status': 'firing'})

    async with manager.queue._lock:
        processing = asyncio.create_task(manager.queue_handle_once())
        await asyncio.sleep(0)
        assert manager.check_owned.call_count == 2
        assert not processing.done()
        manager.check_owned.return_value = False

    await asyncio.wait_for(processing, timeout=1)
    manager.handle_alert.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('supervisor_demoted', [False, True])
@pytest.mark.parametrize('event_type', ['save_maintenance', 'delete_maintenance'])
async def test_websocket_mutation_does_not_start_work_after_ownership_loss(supervisor_demoted, event_type):
    app = FastAPI()
    owned = True
    window = {'id': 'w1'}
    message = {'event': event_type}
    message.update({'data': window} if event_type == 'save_maintenance' else {'id': window['id']})
    app.state.is_standby = False
    app.state.file_lock = Mock(spec=S3Lock, check_owned=lambda: owned)
    app.state.runtime_tasks = set()
    app.state.messenger = SimpleNamespace(users=SimpleNamespace(get_assignable_users=lambda: []))
    effects = AsyncMock()
    app.state.maintenance_manager = SimpleNamespace(
        active_windows_payload=lambda: [], apply_save_side_effects=effects,
    )

    class Socket:
        def __init__(self):
            self.app = app
            self.received = False

        async def receive_text(self):
            if self.received:
                raise WebSocketDisconnect()
            self.received = True
            return json.dumps(message)

        async def send_text(self, data):
            nonlocal owned
            response = json.loads(data)
            if response['event'] == 'maintenance_saved':
                assert response['success'] is True
                # Renewal can fail while the acknowledgement is being sent.
                owned = False
                app.state.is_standby = supervisor_demoted
                if supervisor_demoted:
                    for task in list(app.state.runtime_tasks):
                        task.cancel()
                await asyncio.sleep(0)

        async def close(self, **kwargs):
            pass

    store = Mock(upsert_window=Mock(return_value=(True, [], [])),
                 delete_window=Mock(return_value=(True, [window], [], window)))
    with patch('app.routes.get_maintenance_store', return_value=store), \
            patch('app.routes.incident_ws.connect', new=AsyncMock()), \
            patch('app.routes.incident_ws.disconnect'):
        endpoint = next(route.endpoint for route in create_router('').routes if route.path == '/ws')
        task = asyncio.create_task(endpoint(Socket()))
        result, = await asyncio.gather(task, return_exceptions=True)
        if supervisor_demoted:
            assert isinstance(result, asyncio.CancelledError)
        else:
            assert result is None
        await asyncio.sleep(0)
    effects.assert_not_awaited()
    if event_type == 'save_maintenance':
        store.upsert_window.assert_called_once_with(window, set())
        store.delete_window.assert_not_called()
    else:
        store.delete_window.assert_called_once_with(window['id'])
        store.upsert_window.assert_not_called()
    assert not owned
    assert not app.state.runtime_tasks


@pytest.mark.asyncio
async def test_filesystem_heartbeat_failure_keeps_primary_serving(tmp_path):
    with patch('app.file_lock.get_environment_config', return_value=SimpleNamespace(data_path=str(tmp_path))):
        lock = FileLock()
    lock._active = True
    with patch.object(lock, '_update', return_value=False), \
            patch('app.file_lock.asyncio.sleep', new=AsyncMock()):
        await lock._heartbeat()
    assert not lock._active
    assert lock._heartbeat_failures == lock.MAX_HEARTBEAT_FAILURES

    app = FastAPI()
    app.state.is_standby = False
    app.state.file_lock = lock
    app.state.queue_manager = Mock()
    app.state.queue = SimpleNamespace(put_first=AsyncMock())
    app.add_middleware(StandbyMiddleware)
    app.include_router(create_router(''))
    with patch('app.lifespan._cleanup_application_objects', new=AsyncMock()) as cleanup:
        await asyncio.wait_for(_maintain_primary(asyncio.Event(), lock, app), timeout=1)
    cleanup.assert_not_awaited()
    assert not is_standby_mode(app.state)
    with TestClient(app) as client:
        assert client.get('/readyz').status_code == 200
        assert client.post('/', json={'status': 'firing'}).status_code == 200
    app.state.queue.put_first.assert_awaited_once()
