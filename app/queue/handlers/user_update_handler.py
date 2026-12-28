import asyncio
from datetime import UTC, datetime, timedelta

from app.im.user_store import get_user_store
from app.logging import logger
from app.queue.constants import QueueItemType
from app.queue.handlers.base_handler import BaseHandler


class UserUpdateHandler(BaseHandler):
    """Handle user data refresh via messenger API and persist to UserStore."""
    __slots__: list[str] = []

    async def handle(self, user_id: str):
        if not user_id:
            logger.warning('UserUpdateHandler called with empty user_id')
            return

        if self._removed(user_id):
            return
        try:
            details = await self.app.get_user_details(user_id)
            if self._removed(user_id):
                return
            if details.get('exists'):
                name = self.app.get_config_name_by_user_id(user_id)
                user = self.app.create_user(name or user_id, details)
                self.app._apply_admin_role(user, name)
                self.app.users.add_user(user_id, user, config_name=name)
                write = asyncio.create_task(asyncio.to_thread(get_user_store().save, user_id, self.app.type, details))
                try:
                    await asyncio.shield(write)
                except asyncio.CancelledError:
                    await write  # Finish persistence before releasing the primary lease.
                    raise
                scheduler = self.app._user_scheduler
                assert scheduler is not None
                await scheduler.schedule_refresh(user_id)
                return
            logger.warning('User not found in messenger', extra={'user_id': user_id})
        except Exception as error:  # noqa: BLE001
            logger.warning('Failed to update user', extra={'user_id': user_id, 'error_type': type(error).__name__})
        if not self._removed(user_id):
            await self.queue.put(datetime.now(UTC) + timedelta(minutes=5), QueueItemType.UPDATE_USER, identifier=user_id)

    def _removed(self, user_id):
        if self.app.users.get_user_by_id(user_id) is not None:
            return False
        self.app._user_scheduler.forget(user_id)
        return True
