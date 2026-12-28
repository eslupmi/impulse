import asyncio
import os
from contextlib import asynccontextmanager
from importlib import import_module

from fastapi import FastAPI
from jinja2 import TemplateError

from app.config.config import get_config, load_unified_config, publish_config
from app.config.loader import ConfigValidationError
from app.edition import EDITION
from app.file_lock import FileLock
from app.im.chain.ui_chains_store import ui_chains_store
from app.im.helpers import get_application
from app.im.user_store import UserUpdateScheduler
from app.incident.incidents import Incidents
from app.inhibition.manager import InhibitionManager
from app.jinja_template import JinjaTemplate
from app.logging import logger
from app.maintenance.manager import MaintenanceManager
from app.maintenance.store import get_maintenance_store
from app.metrics import STATUS
from app.middleware import is_standby_mode
from app.queue.manager import AsyncQueueManager
from app.queue.queue import AsyncQueue
from app.route import generate_route
from app.s3_lock import S3Lock
from app.signals import setup_sighup_handler
from app.storage import S3Storage, S3StorageError, get_storage
from app.ui.authentication.cleanup_sessions import run_session_cleanup
from app.ui.authentication.factory import configured_users
from app.ui.websocket import incident_ws
from app.webhook import generate_webhooks

edition_lifespan = import_module(f'{EDITION}.app.lifespan').lifespan


async def _acquire_primary_lock(file_lock: FileLock | S3Lock, *, startup: bool) -> bool:
    if not isinstance(file_lock, S3Lock):
        return file_lock.acquire_lock()

    acquisition = asyncio.create_task(asyncio.to_thread(file_lock.acquire_lock, startup=startup))
    try:
        return await asyncio.shield(acquisition)
    except (Exception, asyncio.CancelledError) as error:
        try:
            if isinstance(error, asyncio.CancelledError):
                await acquisition
        finally:
            await file_lock.release_lock()
        raise


async def _initialize_primary_server(fastapi_app: FastAPI, file_lock: FileLock | S3Lock,
                                     *, startup: bool = True) -> bool:
    if not await _acquire_primary_lock(file_lock, startup=startup):
        if startup and isinstance(file_lock, S3Lock):
            STATUS.set(0)
            logger.info('IMPulse started in standby mode')
        else:
            logger.error("Failed to acquire lock")
        return False

    logger.info("Starting as primary server")

    try:
        if not startup:
            # The standby did not serve reload requests while waiting for the lease.
            candidate = await _read_candidate()
            _require_ownership(file_lock)
            fastapi_app.state.auth_manager.replace_users(configured_users(candidate.app))
            publish_config(candidate)
        if isinstance(file_lock, S3Lock):
            initialization = asyncio.create_task(create_main_objects(fastapi_app))
            ownership_lost = asyncio.create_task(_wait_for_ownership_loss(file_lock))
            try:
                await asyncio.wait({initialization, ownership_lost}, return_when=asyncio.FIRST_COMPLETED)
                _require_ownership(file_lock)
                await initialization
            finally:
                initialization.cancel()
                ownership_lost.cancel()
                await asyncio.gather(initialization, ownership_lost, return_exceptions=True)
        else:
            await create_main_objects(fastapi_app)
        fastapi_app.state.is_standby = False
        STATUS.set(1)
        logger.info('Started as primary server')
        return True
    except (Exception, asyncio.CancelledError) as error:
        if not isinstance(error, asyncio.CancelledError):
            logger.error("Primary server initialization failed", extra={'error': str(error)})
        fastapi_app.state.is_standby = True
        STATUS.set(0)
        await _stop_primary(fastapi_app, file_lock, cancel=True)
        if isinstance(error, asyncio.CancelledError) or (startup and isinstance(error, S3StorageError)):
            raise
        return False


def _require_ownership(file_lock):
    if isinstance(file_lock, S3Lock) and not file_lock.check_owned():
        raise OSError('Storage lock is not owned by this instance')


def _build_runtime(config, previous=None):
    route = generate_route(config.app.route)
    settings = config.messenger
    channels = settings.channels or {'default': {'id': 'default'}}
    bindings = config.channel_manager.initialize(route.get_uniq_channels(), channels, route.channel)
    webhooks = generate_webhooks(config.app.webhooks)
    messenger = get_application(
        settings, bindings, route.channel, task_management_config=config.app.task_management,
        webhooks=webhooks, previous=previous,
    )
    return route, messenger


async def _read_candidate():
    current = get_config().messenger
    candidate = await asyncio.to_thread(load_unified_config, exit_on_error=False)
    for field in ('type', 'address', 'impulse_address'):
        if getattr(current, field, None) != getattr(candidate.messenger, field, None):
            raise ValueError(f"Changing messenger.{field} requires a restart")
    return candidate


async def reload_config(app: FastAPI) -> int:
    state = app.state
    async with state.reload_lock:
        if is_standby_mode(state):
            return 503
        previous = state.messenger
        try:
            candidate = await _read_candidate()
            if is_standby_mode(state) or previous is not state.messenger:
                return 503
            route, messenger = _build_runtime(candidate, previous)
            groups_provider = messenger.provider
            messenger.reuse_runtime(previous)
            users = configured_users(candidate.app)
            rules = candidate.app.inhibit_rules
            inhibition = state.inhibition_manager
            if get_config().app.inhibit_rules != rules:
                inhibition = InhibitionManager(rules, state.incidents, messenger, state.queue)
                inhibition.restore_from_incidents()
        except (ConfigValidationError, ValueError, OSError, TemplateError, KeyError) as error:
            logger.warning("Configuration rejected, keeping current runtime", extra={'error': str(error)})
            return 400

        # Commit without yielding. Neither storage nor provider APIs run in this section.
        if is_standby_mode(state):
            return 503
        state.auth_manager.replace_users(users)
        if inhibition is not state.inhibition_manager:
            state.inhibition_manager.replace_rules(inhibition)
        state.queue_manager.reload_runtime(messenger, messenger.webhooks, route)
        state.route = route
        state.messenger = messenger
        state.webhooks = messenger.webhooks
        state.channel_manager = candidate.channel_manager
        publish_config(candidate)

        messenger.start_sync(previous, groups_provider)
        logger.info("Configuration reloaded")
        return 200


async def create_main_objects(fastapi_app: FastAPI):
    file_lock = getattr(fastapi_app.state, 'file_lock', None)
    _require_ownership(file_lock)
    config_data = get_config()
    ui_chains_store.validate_persisted_steps()
    route, messenger = _build_runtime(config_data)
    webhooks = messenger.webhooks
    fastapi_app.state.messenger = messenger
    stored = await messenger.initialize_async()
    _require_ownership(file_lock)
    incidents = Incidents.create_or_load(messenger.type, messenger.public_url, messenger.team)
    maintenance_store = get_maintenance_store()
    maintenance_store.migrate()
    JinjaTemplate.set_incidents(incidents)
    queue = await AsyncQueue.recreate_queue(incidents)
    _require_ownership(file_lock)
    inhibition_manager = InhibitionManager(
        rules=config_data.app.inhibit_rules,
        incidents=incidents,
        application=messenger,
        queue=queue
    )
    inhibition_manager.restore_from_incidents()
    maintenance_manager = MaintenanceManager(
        store=maintenance_store,
        incidents=incidents,
        application=messenger,
        queue=queue,
    )
    inhibition_manager.attach_maintenance_manager(maintenance_manager)
    await inhibition_manager.reconcile_orphans()
    _require_ownership(file_lock)
    user_scheduler = UserUpdateScheduler(queue, messenger.type)
    await user_scheduler.schedule_all_stored(stored)
    messenger.configure_scheduler(user_scheduler)
    _require_ownership(file_lock)
    queue_manager = AsyncQueueManager(queue, messenger, incidents, webhooks, route, inhibition_manager, maintenance_manager)
    queue_manager.check_owned = file_lock.check_owned if isinstance(file_lock, S3Lock) else None
    fastapi_app.state.queue_manager = queue_manager
    await maintenance_manager.reconcile_all()
    _require_ownership(file_lock)
    await maintenance_manager.schedule_window_starts()
    _require_ownership(file_lock)
    await maintenance_manager.broadcast_active_maintenance()
    _require_ownership(file_lock)
    ui_chains_store.prune_all()
    maintenance_store.prune_expired_windows()

    fastapi_app.state.incidents = incidents
    fastapi_app.state.queue = queue
    fastapi_app.state.inhibition_manager = inhibition_manager
    fastapi_app.state.maintenance_manager = maintenance_manager

    fastapi_app.state.webhooks = webhooks
    fastapi_app.state.route = route
    fastapi_app.state.channel_manager = config_data.channel_manager
    _require_ownership(file_lock)
    queue_manager.start_processing()
    fastapi_app.state.session_cleanup_task = asyncio.create_task(
        run_session_cleanup(fastapi_app.state.auth_manager.session_store)
    )


async def _cancel_application_work(fastapi_app: FastAPI, messenger):
    tasks = set(getattr(fastapi_app.state, 'runtime_tasks', ()))
    if messenger is not None:
        tasks.update(messenger._async_tasks)
        if messenger._user_scheduler is not None:
            tasks.update(messenger._user_scheduler._async_tasks)
    tasks.discard(asyncio.current_task())
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    sockets = list(incident_ws.connections)
    await asyncio.gather(*(socket.close(code=1012) for socket in sockets), return_exceptions=True)
    for socket in sockets:
        incident_ws.disconnect(socket)


async def _drain_session_cleanup(cleanup_task: asyncio.Future[None]) -> None:
    error, = await asyncio.gather(cleanup_task, return_exceptions=True)
    if isinstance(error, Exception):
        logger.error("Auth session cleanup stopped unexpectedly", extra={"error_type": type(error).__name__})


async def _cleanup_application_objects(fastapi_app: FastAPI, cancel=False):
    cleanup_task = getattr(fastapi_app.state, 'session_cleanup_task', None)
    if cleanup_task is not None:
        cleanup_task.cancel()
    try:
        queue_manager = getattr(fastapi_app.state, 'queue_manager', None)
        if queue_manager:
            await queue_manager.stop_processing(cancel=cancel)
        messenger = getattr(fastapi_app.state, 'messenger', None)
        await _cancel_application_work(fastapi_app, messenger)
        if messenger is not None:
            await messenger.close()
        fastapi_app.state.queue_manager = None
        fastapi_app.state.messenger = None
    finally:
        if cleanup_task is not None:
            await _drain_session_cleanup(cleanup_task)
            fastapi_app.state.session_cleanup_task = None


async def _stop_primary(fastapi_app: FastAPI, file_lock: FileLock | S3Lock, *, cancel=False):
    async def cleanup_and_release():
        try:
            await _cleanup_application_objects(fastapi_app, cancel=cancel)
        finally:
            await file_lock.release_lock()

    # Shutdown can cancel the supervisor while it is demoting the primary.
    teardown = asyncio.create_task(cleanup_and_release())
    try:
        await asyncio.shield(teardown)
    except asyncio.CancelledError:
        await teardown
        raise


async def _start_server(fastapi_app: FastAPI, file_lock: FileLock | S3Lock):
    if isinstance(file_lock, S3Lock):
        await _initialize_primary_server(fastapi_app, file_lock)
        return

    can_take_over = file_lock.can_take_over_lock()
    if file_lock.is_locked() and not can_take_over:
        logger.info("Another IMPulse instance is running, working as standby server")
        hostname, pid = file_lock.get_lock_info()
        STATUS.set(0)
        logger.debug("Lock held by another instance", extra={'hostname': hostname, 'pid': pid})
        logger.info('IMPulse started in standby mode')
        return

    if can_take_over:
        hostname, pid = file_lock.get_lock_info()
        logger.debug("Taking over from dead process", extra={'hostname': hostname, 'pid': pid})
    if not await _initialize_primary_server(fastapi_app, file_lock):
        logger.error('Primary server start failed, entering standby mode')


@asynccontextmanager
async def lifespan(fastapi_app: FastAPI):
    if 'CORS_ALLOWED_ORIGINS' in os.environ:
        logger.warning('CORS_ALLOWED_ORIGINS is deprecated and ignored, remove it from your environment')

    storage = get_storage()
    file_lock: FileLock | S3Lock
    if isinstance(storage, S3Storage):
        file_lock = S3Lock(storage)
        storage.check_owned = file_lock.check_owned
    else:
        file_lock = FileLock()

    fastapi_app.state.file_lock = file_lock
    fastapi_app.state.is_standby = True
    fastapi_app.state.runtime_tasks = set()
    fastapi_app.state.reload_lock = asyncio.Lock()
    setup_sighup_handler(fastapi_app, reload_config)
    fastapi_app.state.session_cleanup_task = None
    fastapi_app.state.queue_manager = None
    fastapi_app.state.messenger = None
    fastapi_app.state.queue = AsyncQueue()
    fastapi_app.state.inhibition_manager = None
    fastapi_app.state.maintenance_manager = None

    await _start_server(fastapi_app, file_lock)
    try:
        async with edition_lifespan(fastapi_app), _supervise_primary(fastapi_app, file_lock):
            yield
    finally:
        was_primary = fastapi_app.state.queue_manager is not None or fastapi_app.state.messenger is not None
        fastapi_app.state.is_standby = True
        STATUS.set(0)
        if was_primary:
            await _stop_primary(fastapi_app, file_lock)
            logger.info('Shutdown complete')
        else:
            logger.info('Shutting down standby server')


@asynccontextmanager
async def _supervise_primary(fastapi_app: FastAPI, file_lock: FileLock | S3Lock):
    shutdown_event = asyncio.Event()
    ownership_task = asyncio.create_task(_maintain_primary(shutdown_event, file_lock, fastapi_app))
    try:
        yield
    finally:
        shutdown_event.set()
        ownership_task.cancel()
        error, = await asyncio.gather(ownership_task, return_exceptions=True)
        if isinstance(error, Exception):
            raise error


async def _maintain_primary(shutdown_event, file_lock, fastapi_app) -> None:
    while not shutdown_event.is_set():
        if fastapi_app.state.is_standby:
            await file_lock.wait_for_unlock()
            if shutdown_event.is_set():
                break
            logger.info('Transitioning to primary server')
            if not await _initialize_primary_server(fastapi_app, file_lock, startup=False):
                logger.error('Transition failed, retrying')
                try:
                    await asyncio.wait_for(shutdown_event.wait(), timeout=5.0)
                except TimeoutError:
                    pass
            continue
        if not isinstance(file_lock, S3Lock):
            return
        await _wait_for_ownership_loss(file_lock)
        fastapi_app.state.is_standby = True
        STATUS.set(0)
        logger.error('Storage lock lost, entering standby mode')
        await _stop_primary(fastapi_app, file_lock, cancel=True)


async def _wait_for_ownership_loss(file_lock: S3Lock):
    while file_lock.check_owned():
        await asyncio.sleep(0.25)
