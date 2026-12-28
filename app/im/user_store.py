import asyncio
import os
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import yaml

from app.config.environment import get_environment_config
from app.im.registry import get_provider_registry
from app.logging import logger
from app.queue.constants import QueueItemType
from app.storage import S3Storage, get_storage

if TYPE_CHECKING:
    from app.queue.queue import AsyncQueue

USER_REFRESH_HOURS = 12


class UserStore:
    """User data storage in data/users/<user_id>.yml using the selected backend."""
    
    def get(self, user_id: str) -> dict[str, Any] | None:
        file_path = self._get_user_file_path(user_id)
        try:
            with self._storage.open(file_path, 'r') as f:
                return yaml.load(f, Loader=yaml.CLoader)
        except FileNotFoundError:
            return None
        except (OSError, yaml.YAMLError) as e:
            if isinstance(self._storage, S3Storage) and isinstance(e, OSError):
                raise
            logger.warning('Failed to read user file', extra={'user_id': user_id, 'error': str(e)})
            return None

    def get_all_users_by_type(self, messenger_type: str) -> dict[str, dict[str, Any]]:
        """Get all stored users for a specific messenger type."""
        return {
            user_id: user_data
            for user_id, user_data in self.get_all().items()
            if user_data.get('messenger_type') == messenger_type
        }

    def get_all(self) -> dict[str, dict[str, Any]]:
        users: dict[str, dict[str, Any]] = {}
        if not self._storage.exists(self._users_path):
            return users

        for filename in self._storage.listdir(self._users_path):
            if not filename.endswith('.yml'):
                continue
            user_id = filename[:-4]
            user_data = self.get(user_id)
            if user_data:
                users[user_id] = user_data

        return users
    
    def get_next_refresh_time(self, user_id: str) -> datetime:
        user_data = self.get(user_id)
        return self.get_refresh_time_from_data(user_data)

    @staticmethod
    def get_refresh_time_from_data(user_data: dict[str, Any] | None) -> datetime:
        updated_at = (user_data or {}).get('updated_at')
        try:
            if isinstance(updated_at, str):
                updated_at = datetime.fromisoformat(updated_at)
            if isinstance(updated_at, datetime) and updated_at.tzinfo:
                return updated_at + timedelta(hours=USER_REFRESH_HOURS)
        except (ValueError, OverflowError):
            pass
        return datetime.now(UTC)

    @classmethod
    def is_data_expired(cls, user_data: dict[str, Any]) -> bool:
        return cls.get_refresh_time_from_data(user_data) <= datetime.now(UTC)

    def is_expired(self, user_id: str) -> bool:
        return self.get_next_refresh_time(user_id) <= datetime.now(UTC)

    def save(self, user_id: str, messenger_type: str, user_data: dict[str, Any]) -> None:
        file_path = self._get_user_file_path(user_id)
        data = self.serialize(messenger_type, user_data)
        try:
            with self._storage.open(file_path, 'w') as f:
                yaml.dump(data, f, default_flow_style=False, allow_unicode=True)
            logger.debug('Saved user data', extra={'user_id': user_id})
        except OSError as e:
            logger.error('Failed to save user file', extra={'user_id': user_id, 'error': str(e)})

    @staticmethod
    def serialize(messenger_type: str, user_data: dict[str, Any], updated_at: datetime | None = None) -> dict[str, Any]:
        return {
            'email': user_data.get('email'),
            'full_name': user_data.get('full_name'),
            'messenger_type': messenger_type,
            'timezone': user_data.get('timezone'),
            'updated_at': updated_at or datetime.now(UTC),
            'username': user_data.get('username'),
        }
    
    ### PRIVATE METHODS ###

    def _get_user_file_path(self, user_id: str) -> str:
        safe_id = str(user_id).replace('/', '_').replace('\\', '_')
        return os.path.join(self._users_path, f"{safe_id}.yml")
    
    def __init__(self):
        env_config = get_environment_config()
        self._storage = get_storage(env_config)
        self._users_path = os.path.join(env_config.storage_root, "users")
        self._storage.makedirs(self._users_path)
    

_user_store: UserStore | None = None


def get_user_store() -> UserStore:
    global _user_store
    if _user_store is None:
        _user_store = UserStore()
    return _user_store


class UserUpdateScheduler:
    """Handles scheduling of user data refresh tasks."""
    
    def __init__(self, queue: 'AsyncQueue', messenger_type: str):
        self._queue = queue
        self._messenger_type = messenger_type
        self._gap_seconds = get_provider_registry().resolve(messenger_type).descriptor.user_update_gap_seconds
        self._async_tasks: set = set()
        self._scheduled: set[str] = set()
        self._pending: asyncio.Task | None = None
    
    async def schedule_all_stored(self, stored_users) -> None:
        """Schedule updates for all stored users at startup.
        
        - Expired users: schedule with gaps between UPDATE_USER items
        - Non-expired users: schedule at updated_at + 12h
        """
        if not stored_users:
            return
        last_immediate_schedule = datetime.now(UTC)
        for user_id, user_data in stored_users.items():
            schedule_time = UserStore.get_refresh_time_from_data(user_data)
            if schedule_time <= datetime.now(UTC):
                last_immediate_schedule += timedelta(seconds=self._gap_seconds)
                schedule_time = last_immediate_schedule
            self._scheduled.add(user_id)
            await self._queue.put(schedule_time, QueueItemType.UPDATE_USER, identifier=user_id)
        
        logger.debug('Scheduled user refresh tasks', extra={'count': len(stored_users)})
    
    def schedule_missing(self, user_ids) -> None:
        """Queue new IDs at provider cadence, independent of the 12-hour refresh tail."""
        if self._pending:
            self._pending.cancel()

        async def enqueue():
            for user_id in user_ids:
                if user_id in self._scheduled:
                    continue
                await self._queue.put(datetime.now(UTC), QueueItemType.UPDATE_USER, identifier=user_id)
                self._scheduled.add(user_id)
                await asyncio.sleep(self._gap_seconds)

        self._pending = self._track(enqueue())

    def forget(self, user_id: str) -> None:
        self._scheduled.discard(user_id)

    def schedule_update(self, user_id: str) -> None:
        if user_id in self._scheduled:
            return
        self._scheduled.add(user_id)
        self._track(self.schedule_refresh(user_id))

    async def schedule_refresh(self, user_id: str) -> None:
        latest = await self._queue.get_latest_item_by_type(QueueItemType.UPDATE_USER)
        when = datetime.now(UTC) + timedelta(hours=USER_REFRESH_HOURS)
        if latest and latest > when:
            when = latest + timedelta(seconds=self._gap_seconds)
        await self._queue.put(when, QueueItemType.UPDATE_USER, identifier=user_id)

    def _track(self, work):
        task = asyncio.create_task(work)
        self._async_tasks.add(task)
        task.add_done_callback(self._async_tasks.discard)
        return task
