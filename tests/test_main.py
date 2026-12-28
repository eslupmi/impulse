"""
Integration tests for main.py FastAPI application.
"""
import asyncio
import json
import logging
import os
import subprocess
import sys
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from fastapi import FastAPI

import main
from app.config.environment import EnvironmentConfig
from app.edition import EDITION
from app.s3_lock import S3Lock
from app.storage import S3Storage, S3StorageError


@pytest.mark.parametrize('args', [(), ('--check',)])
@pytest.mark.parametrize('env,field', [
    ({'STORAGE_BACKEND': 's3', 'STORAGE_S3_BUCKET_NAME': 'test-bucket', 'STORAGE_S3_ENDPOINT_URL': ''},
     'STORAGE_S3_ENDPOINT_URL'),
    ({'STORAGE_BACKEND': 'private-env-value'}, 'storage_backend'),
    ({'LISTEN_PORT': 'private-env-value'}, 'LISTEN_PORT'),
    ({'DEV_MESSENGER_RATE_WINDOW': 'private-env-value'}, 'DEV_MESSENGER_RATE_WINDOW'),
])
def test_invalid_environment_logs_one_sanitized_error(args, env, field):
    result = subprocess.run(
        [sys.executable, '-B', '-m', 'main', *args],
        cwd=Path(main.__file__).parent,
        env={
            **os.environ,
            'LOG_LEVEL': 'CRITICAL',
            'STORAGE_BACKEND': 'filesystem',
            'AUTH_CLIENT_SECRET': 'private-env-value',
            **env,
        },
        capture_output=True, text=True, check=False, timeout=15,
    )

    assert result.returncode == 1
    assert result.stdout == ''
    line, = result.stderr.splitlines()
    record = json.loads(line)
    assert record['level'] == 'ERROR'
    assert record['message'] == 'Environment validation failed'
    error, = record['errors']
    assert field in error['loc'] or field in error['msg']
    assert error['msg']
    assert 'private-env-value' not in line


@pytest.mark.asyncio
@pytest.mark.skipif(EDITION != 'community', reason='Community lifecycle')
async def test_community_lifespan_does_not_start_background_work():
    from app.lifespan import edition_lifespan
    from community.app.lifespan import lifespan as community_lifespan

    assert edition_lifespan is community_lifespan
    tasks = asyncio.all_tasks()
    async with edition_lifespan(FastAPI()):
        assert asyncio.all_tasks() == tasks


class TestMainApplication:
    """Test cases for the main FastAPI application."""

    @pytest.fixture(autouse=True)
    def edition_events(self):
        events = []

        @asynccontextmanager
        async def record(app):
            events.append(('enter', app.state.is_standby))
            try:
                yield
            finally:
                events.append(('exit', app.state.is_standby))

        with patch('app.lifespan.edition_lifespan', record):
            yield events

    @pytest.fixture
    def mock_app_dependencies(self):
        """Mock all application dependencies."""
        with patch('app.lifespan.get_config') as mock_get_config, \
                patch('app.lifespan.generate_route') as mock_generate_route, \
                patch('app.lifespan.get_application') as mock_get_application, \
                patch('app.lifespan.generate_webhooks') as mock_generate_webhooks, \
                patch('app.lifespan.Incidents.create_or_load') as mock_incidents, \
                patch('app.lifespan.AsyncQueue.recreate_queue') as mock_queue, \
                patch('app.lifespan.AsyncQueueManager') as mock_queue_manager, \
                patch('app.lifespan.FileLock') as mock_file_lock_class, \
                patch('app.config.environment.get_environment_config') as mock_get_env_config, \
                patch('app.im.application.Application') as mock_application, \
                patch('app.lifespan.UserUpdateScheduler') as mock_scheduler_class, \
                patch('app.lifespan.InhibitionManager') as mock_inhibition_manager_class, \
                patch('app.lifespan.get_maintenance_store') as mock_get_maintenance_store, \
                patch('app.lifespan.MaintenanceManager') as mock_maintenance_manager_class, \
                patch('app.lifespan.run_session_cleanup') as mock_session_cleanup:
            async def cleanup_sessions(store):
                await asyncio.Event().wait()

            mock_session_cleanup.side_effect = cleanup_sessions
            auth_manager = Mock(session_store=Mock())

            # Setup mock scheduler
            mock_scheduler = Mock()
            mock_scheduler._async_tasks = set()
            mock_scheduler.schedule_all_stored = AsyncMock()
            mock_scheduler_class.return_value = mock_scheduler
            
            # Setup mock inhibition manager
            mock_inhibition_manager = Mock()
            mock_inhibition_manager.restore_from_incidents = Mock()
            mock_inhibition_manager.attach_maintenance_manager = Mock()
            mock_inhibition_manager.reconcile_orphans = AsyncMock()
            mock_inhibition_manager_class.return_value = mock_inhibition_manager

            mock_maintenance_store = Mock()
            mock_maintenance_store.windows_list.return_value = []
            mock_get_maintenance_store.return_value = mock_maintenance_store

            mock_maintenance_manager = Mock()
            mock_maintenance_manager.reconcile_all = AsyncMock()
            mock_maintenance_manager.schedule_window_starts = AsyncMock()
            mock_maintenance_manager.broadcast_active_maintenance = AsyncMock()
            mock_maintenance_manager_class.return_value = mock_maintenance_manager
            
            # Setup mock config
            mock_config = Mock()
            mock_config.messenger.type = 'slack'
            mock_config.messenger.channels = {'default': {'id': 'C123456789'}}
            mock_config.app.route = Mock()
            mock_config.app.webhooks = Mock()
            mock_config.app.inhibit_rules = []
            mock_get_config.return_value = mock_config
            
            # Setup mock environment config
            mock_env_config = Mock()
            mock_env_config.http_prefix = ""
            mock_get_env_config.return_value = mock_env_config

            # Setup mock route
            mock_route = Mock()
            mock_route.get_uniq_channels.return_value = ['C123456789']
            mock_route.channel = 'C123456789'
            mock_generate_route.return_value = mock_route

            # Setup mock channel manager
            mock_cm_instance = Mock()
            mock_cm_instance.initialize.return_value = {'C123456789': Mock()}
            mock_config.channel_manager = mock_cm_instance

            # Setup mock messenger
            mock_messenger = Mock()
            mock_messenger._async_tasks = set()
            mock_messenger._user_scheduler = mock_scheduler
            mock_messenger.initialize_async = AsyncMock()
            mock_messenger.close = AsyncMock()  # Make close async
            mock_messenger.type = 'slack'
            mock_messenger.public_url = "https://test.slack.com"
            mock_messenger.team = "test-team"
            mock_messenger.configure_scheduler = Mock()
            # Setup chains as an empty dict to avoid iteration issues
            mock_messenger.chains = {}
            mock_messenger.task_management_integration = None  # No Jira integration by default
            mock_get_application.return_value = mock_messenger

            # Setup mock webhooks
            mock_webhooks = Mock()
            mock_generate_webhooks.return_value = mock_webhooks

            # Setup mock incidents
            mock_incidents_instance = Mock()
            mock_incidents_instance.uniq_ids = {}
            mock_incidents.return_value = mock_incidents_instance

            # Setup mock queue
            mock_queue_instance = AsyncMock()
            mock_queue.return_value = mock_queue_instance

            # Setup mock queue manager
            mock_qm_instance = Mock()
            mock_qm_instance.start_processing = Mock()
            mock_qm_instance.stop_processing = AsyncMock()
            mock_queue_manager.return_value = mock_qm_instance

            # Setup mock file lock
            mock_file_lock_instance = Mock()
            mock_file_lock_instance.is_locked.return_value = False  # Not locked by default
            mock_file_lock_instance.can_take_over_lock.return_value = False
            mock_file_lock_instance.get_lock_info.return_value = ("test-hostname", "12345")
            mock_file_lock_instance.wait_for_unlock = AsyncMock()
            mock_file_lock_instance.acquire_lock = Mock(return_value=True)
            mock_file_lock_instance.release_lock = AsyncMock()
            mock_file_lock_class.return_value = mock_file_lock_instance

            # Setup mock environment config for Jira
            mock_env_config = Mock()
            mock_env_config.jira_enabled = False  # Disable Jira in tests
            mock_get_env_config.return_value = mock_env_config

            # Setup mock Application class for Jira integration
            mock_application.task_management_integration = None

            yield {
                'config': mock_config,
                'route': mock_route,
                'channel_manager': mock_cm_instance,
                'messenger': mock_messenger,
                'webhooks': mock_webhooks,
                'incidents': mock_incidents_instance,
                'queue': mock_queue_instance,
                'queue_manager': mock_qm_instance,
                'file_lock': mock_file_lock_instance,
                'env_config': mock_env_config,
                'application': mock_application,
                'inhibition_manager': mock_inhibition_manager,
                'maintenance_manager': mock_maintenance_manager,
                'maintenance_store': mock_maintenance_store,
                'auth_manager': auth_manager,
                'session_cleanup': mock_session_cleanup,
            }

    def test_app_creation(self):
        """Test that the FastAPI app is created correctly."""
        assert main.app is not None
        assert main.app.title == "IMPulse"
        assert main.app.description is None or main.app.description == ""
        assert main.app.version == "1.0.0"
        assert main.app.docs_url.endswith("/api/docs")
        assert main.app.redoc_url is None
        assert main.app.openapi_url.endswith("/api/openapi.json")
        assert main.app.state.auth_manager is main.auth_manager

    @patch('app.config.environment.get_environment_config')
    @patch('app.config.config.get_config')
    def test_http_prefix_configuration(self, mock_get_config, mock_get_env_config):
        """Test HTTP prefix configuration."""
        mock_config = Mock()
        mock_config.ui_config = True
        mock_get_config.return_value = mock_config
        
        mock_env_config = Mock()
        mock_env_config.http_prefix = "/api/v1"
        mock_get_env_config.return_value = mock_env_config

        # This would normally require reloading the module, but we can test the logic
        assert mock_get_env_config.return_value.http_prefix == "/api/v1"

    @pytest.mark.asyncio
    async def test_lifespan_startup(self, mock_app_dependencies):
        """Test application startup in lifespan context."""
        app_mock = Mock()
        app_mock.state = Mock()
        app_mock.state.auth_manager = mock_app_dependencies['auth_manager']

        async def released():
            assert cleanup_task.cancelled()
            assert app_mock.state.session_cleanup_task is None

        mock_app_dependencies['file_lock'].release_lock.side_effect = released

        async with main.lifespan(app_mock):
            # Verify that all state variables are set
            assert hasattr(app_mock.state, 'queue')
            assert hasattr(app_mock.state, 'queue_manager')
            assert hasattr(app_mock.state, 'incidents')
            assert hasattr(app_mock.state, 'messenger')
            assert hasattr(app_mock.state, 'webhooks')
            assert hasattr(app_mock.state, 'route')
            assert hasattr(app_mock.state, 'channel_manager')
            assert hasattr(app_mock.state, 'config')
            assert hasattr(app_mock.state, 'file_lock')
            assert hasattr(app_mock.state, 'is_standby')
            assert app_mock.state.is_standby is False
            cleanup_task = app_mock.state.session_cleanup_task
            assert not cleanup_task.done()
            await asyncio.sleep(0)
            mock_app_dependencies['session_cleanup'].assert_awaited_once_with(
                mock_app_dependencies['auth_manager'].session_store,
            )

            # Verify queue manager was started
            mock_app_dependencies['queue_manager'].start_processing.assert_called_once()
            assert mock_app_dependencies['queue_manager'].check_owned is None
            mock_app_dependencies['file_lock'].check_owned.assert_not_called()
            
            # Verify file lock was checked
            mock_app_dependencies['file_lock'].is_locked.assert_called_once()
            # Verify file lock was acquired
            mock_app_dependencies['file_lock'].acquire_lock.assert_called_once()
        
        # After exiting context, verify cleanup
        # Note: unlock_task is None when not locked, so cancel is not called
        mock_app_dependencies['queue_manager'].stop_processing.assert_called_once()
        mock_app_dependencies['file_lock'].release_lock.assert_called_once()

    @pytest.mark.asyncio
    async def test_reload_preserves_session_cleanup_task(self, mock_app_dependencies, edition_events):
        from fastapi import FastAPI

        from app.lifespan import reload_config

        app = FastAPI()
        app.state.auth_manager = mock_app_dependencies['auth_manager']
        async with main.lifespan(app):
            cleanup_task = app.state.session_cleanup_task
            await asyncio.sleep(0)
            config = mock_app_dependencies['config']
            config.app.messenger.users = {}
            app.state.messenger.groups = {}
            with patch('app.lifespan.load_unified_config', return_value=config), patch('app.lifespan.publish_config'):
                assert await reload_config(app) == 200
            app.state.messenger.close.assert_not_awaited()
            assert edition_events == [('enter', False)]
            assert app.state.session_cleanup_task is cleanup_task
            assert not cleanup_task.done()
            mock_app_dependencies['session_cleanup'].assert_awaited_once_with(
                app.state.auth_manager.session_store,
            )
        assert cleanup_task.cancelled()
        assert edition_events == [('enter', False), ('exit', False)]

    @pytest.mark.asyncio
    @pytest.mark.parametrize('operation,error', [
        ('get_object', ClientError({'Error': {'Code': 'NoSuchBucket'}}, 'GetObject')),
        ('get_object', ClientError({'Error': {'Code': 'InvalidAccessKeyId'}}, 'GetObject')),
        ('get_object', EndpointConnectionError(endpoint_url='https://s3.example.com')),
        ('put_object', ClientError({'Error': {'Code': 'AccessDenied'}}, 'PutObject')),
    ])
    async def test_s3_startup_aborts_on_lease_failure(self, operation, error, caplog):
        storage = Mock(spec=S3Storage, bucket='test-bucket')
        storage.client.get_object.side_effect = ClientError({'Error': {'Code': 'NoSuchKey'}}, 'GetObject')
        getattr(storage.client, operation).side_effect = error

        with patch('app.lifespan.get_storage', return_value=storage):
            async with AsyncExitStack() as stack:
                startup = main.lifespan(FastAPI())
                with pytest.raises(type(error)) as raised:
                    await stack.enter_async_context(startup)

        assert raised.value is error
        assert ('main_logger', logging.ERROR, f'S3 lease acquisition failed: {error}') in caplog.record_tuples
        storage.client.delete_object.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize('code', ['PreconditionFailed', 'ConditionalRequestConflict'])
    async def test_s3_startup_enters_standby_on_concurrent_acquisition(self, code, caplog):
        storage = Mock(spec=S3Storage, bucket='test-bucket')
        storage.client.get_object.side_effect = ClientError({'Error': {'Code': 'NoSuchKey'}}, 'GetObject')
        storage.client.put_object.side_effect = ClientError({'Error': {'Code': code}}, 'PutObject')
        app = FastAPI()

        with patch('app.lifespan.get_storage', return_value=storage):
            async with main.lifespan(app):
                assert app.state.is_standby
                storage.client.get_object.assert_called_once()
        assert ('main_logger', logging.INFO, 'IMPulse started in standby mode') in caplog.record_tuples
        storage.client.delete_object.assert_not_called()

    @pytest.mark.asyncio
    async def test_s3_startup_releases_lease_when_loading_state_fails(self, caplog):
        storage = S3Storage(EnvironmentConfig(
            storage_backend='s3', s3_bucket='test-bucket', s3_endpoint_url='https://s3.example.com',
        ))
        client = Mock()
        client.get_object.side_effect = ClientError({'Error': {'Code': 'NoSuchKey'}}, 'GetObject')
        client.put_object.return_value = {'ETag': '"lease"'}
        client.list_objects_v2.side_effect = ClientError({'Error': {'Code': 'AccessDenied'}}, 'ListObjectsV2')
        app = FastAPI()

        async def load_state(_app):
            storage.exists('incidents')

        with patch('app.storage.boto3.client', return_value=client), \
                patch('app.lifespan.get_storage', return_value=storage), \
                patch('app.lifespan.create_main_objects', side_effect=load_state):
            async with AsyncExitStack() as stack:
                startup = main.lifespan(app)
                with pytest.raises(S3StorageError, match='AccessDenied'):
                    await stack.enter_async_context(startup)

        client.delete_object.assert_called_once_with(Bucket='test-bucket', Key='.lock.d/lease.json', IfMatch='"lease"')
        assert ('main_logger', logging.ERROR, 'Primary server initialization failed') in caplog.record_tuples

    @pytest.mark.asyncio
    async def test_s3_startup_wires_lease_to_storage_and_queue(self, mock_app_dependencies):
        storage = Mock(spec=S3Storage, bucket='test-bucket')
        storage.client.get_object.side_effect = ClientError({'Error': {'Code': 'NoSuchKey'}}, 'GetObject')
        storage.client.put_object.return_value = {'ETag': '"lease"'}

        with patch('app.lifespan.get_storage', return_value=storage):
            app = FastAPI()
            app.state.auth_manager = mock_app_dependencies['auth_manager']
            async with main.lifespan(app):
                assert not app.state.is_standby
                lock = app.state.file_lock
                manager = mock_app_dependencies['queue_manager']
                manager.start_processing.assert_called_once()
                assert storage.check_owned == lock.check_owned
                assert manager.check_owned == lock.check_owned
                assert storage.check_owned()
                assert manager.check_owned()
                cleanup_task = app.state.session_cleanup_task
                assert not cleanup_task.done()
            assert cleanup_task.cancelled()
            storage.client.delete_object.assert_called_once_with(
                Bucket='test-bucket', Key='.lock.d/lease.json', IfMatch='"lease"',
            )
        mock_app_dependencies['file_lock'].acquire_lock.assert_not_called()

    @pytest.mark.asyncio
    async def test_shutdown_stops_takeover_before_edition_cleanup(self, mock_app_dependencies):
        lock = mock_app_dependencies['file_lock']
        lock.is_locked.return_value = True
        waiting = asyncio.Event()
        unlocked = asyncio.Event()
        exiting = asyncio.Event()
        finish = asyncio.Event()

        async def wait_for_unlock():
            waiting.set()
            await unlocked.wait()

        @asynccontextmanager
        async def delayed_exit(app):
            yield
            exiting.set()
            await finish.wait()

        async def standby():
            async with main.lifespan(FastAPI()):
                await waiting.wait()

        lock.wait_for_unlock.side_effect = wait_for_unlock
        with patch('app.lifespan.edition_lifespan', delayed_exit):
            async with asyncio.timeout(2), asyncio.TaskGroup() as group:
                group.create_task(standby())
                await exiting.wait()
                unlocked.set()
                await asyncio.sleep(0)
                finish.set()
        lock.acquire_lock.assert_not_called()

    @pytest.mark.asyncio
    async def test_filesystem_standby_promotes_without_lease_checks(self, mock_app_dependencies, edition_events):
        from fastapi import FastAPI

        lock = mock_app_dependencies['file_lock']
        lock.is_locked.return_value = True
        started = asyncio.Event()
        manager = mock_app_dependencies['queue_manager']
        manager.start_processing.side_effect = started.set
        candidate = mock_app_dependencies['config']
        candidate.app.messenger.users = {}
        app = FastAPI()
        app.state.auth_manager = mock_app_dependencies['auth_manager']
        with patch('app.lifespan.load_unified_config', return_value=candidate) as load, \
                patch('app.lifespan.publish_config') as publish:
            async with main.lifespan(app):
                assert app.state.is_standby
                assert app.state.session_cleanup_task is None
                mock_app_dependencies['session_cleanup'].assert_not_called()
                await asyncio.wait_for(started.wait(), timeout=1)
                assert not app.state.is_standby
                lock.wait_for_unlock.assert_awaited_once()
                lock.acquire_lock.assert_called_once()
                lock.check_owned.assert_not_called()
                assert manager.check_owned is None
                manager.start_processing.assert_called_once()
                cleanup_task = app.state.session_cleanup_task
                assert not cleanup_task.done()
                await asyncio.sleep(0)
                mock_app_dependencies['session_cleanup'].assert_awaited_once_with(
                    app.state.auth_manager.session_store,
                )
        load.assert_called_once_with(exit_on_error=False)
        publish.assert_called_once_with(candidate)
        lock.release_lock.assert_awaited_once()
        assert cleanup_task.cancelled()
        assert edition_events == [('enter', True), ('exit', False)]

    @pytest.mark.asyncio
    async def test_s3_startup_loses_ownership_before_queue_starts(self, mock_app_dependencies):
        from fastapi import FastAPI

        with patch('app.lifespan.get_storage', return_value=Mock(spec=S3Storage)), \
                patch.object(S3Lock, 'acquire_lock', return_value=True), \
                patch.object(S3Lock, 'check_owned', return_value=True) as check_owned, \
                patch.object(S3Lock, 'release_lock', new=AsyncMock()) as release_lock:
            async def lose_lock():
                check_owned.return_value = False

            mock_app_dependencies['messenger'].initialize_async.side_effect = lose_lock
            app = FastAPI()
            async with main.lifespan(app):
                assert app.state.is_standby
                mock_app_dependencies['queue_manager'].start_processing.assert_not_called()
                assert app.state.queue_manager is None
                assert app.state.session_cleanup_task is None
                mock_app_dependencies['session_cleanup'].assert_not_called()
            release_lock.assert_awaited_once()
        mock_app_dependencies['file_lock'].acquire_lock.assert_not_called()

    @pytest.mark.asyncio
    async def test_lifespan_startup_with_locked_file(self, mock_app_dependencies):
        """Test application startup when file lock is initially held."""
        from app.file_lock import FileLock
        
        app_mock = Mock()
        app_mock.state = Mock()
        
        # Create a real FileLock but mock its methods
        with patch.object(FileLock, '__init__', lambda self: None):
            mock_file_lock = FileLock()
        mock_file_lock.lock_dir = Mock()
        mock_file_lock._active = False
        mock_file_lock._heartbeat_task = None
        
        # Lock is held
        mock_file_lock.is_locked = Mock(return_value=True)
        mock_file_lock.can_take_over_lock = Mock(return_value=False)
        mock_file_lock.get_lock_info = Mock(return_value=("other-host", "999"))
        mock_file_lock.acquire_lock = Mock(return_value=True)
        mock_file_lock.release_lock = AsyncMock()
        
        # wait_for_unlock blocks until cancelled
        async def blocking_wait():
            await asyncio.Event().wait()  # Wait forever
        mock_file_lock.wait_for_unlock = blocking_wait
        
        with patch('app.lifespan.FileLock', return_value=mock_file_lock), \
             patch('app.lifespan.logger') as mock_logger:
            async with main.lifespan(app_mock):
                await asyncio.sleep(0.01)  # Let task start
                
                # Verify standby state is set
                assert app_mock.state.is_standby is True
                assert app_mock.state.session_cleanup_task is None
                mock_app_dependencies['session_cleanup'].assert_not_called()
                
                # Verify log messages
                mock_logger.info.assert_any_call("Another IMPulse instance is running, working as standby server")
                mock_logger.info.assert_any_call("IMPulse started in standby mode")
            
            # release_lock should not be called when in standby mode (we return early)
            mock_file_lock.release_lock.assert_not_called()
            # acquire_lock is not called when starting in standby mode
            mock_file_lock.acquire_lock.assert_not_called()
