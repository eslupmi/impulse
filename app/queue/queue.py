import asyncio
from collections import namedtuple
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from app.logging import logger
from app.queue.constants import QueueItemType

if TYPE_CHECKING:
    from app.incident.incident import Incident

QueueItem = namedtuple('QueueItem', ['datetime', 'type', 'uniq_id', 'identifier', 'data'])


class AsyncQueue:
    """Async queue implementation using asyncio.Queue and priority handling"""
    
    def __init__(self):
        self._items = []
        self._lock = asyncio.Lock()

    async def delete_by_id(self, uniq_id: str, delete_steps: bool = True, delete_status: bool = True):
        """Delete items by incident uniq_id"""
        async with self._lock:
            self._delete_by_id_internal(uniq_id, delete_steps, delete_status)
    
    async def delete_by_id_and_type(self, uniq_id: str, type_: str):
        """Delete items by incident uniq_id and type"""
        async with self._lock:
            self._delete_by_id_and_type_internal(uniq_id, type_)

    async def delete_by_id_type_and_data(self, uniq_id: str, type_: str, data: Any):
        """Delete items by incident uniq_id, type, and payload data."""
        async with self._lock:
            self._delete_by_id_type_and_data_internal(uniq_id, type_, data)

    async def delete_by_type(self, type_: str):
        """Delete all items of a specific type."""
        async with self._lock:
            self._delete_by_type_internal(type_)

    async def get_first_item_datetime(self) -> datetime | None:
        """Get datetime of the next item that's ready to be processed (if any)."""
        async with self._lock:
            if self._items:
                return self._items[0].datetime
        return None

    async def get_items_count(self) -> int:
        """Get count of items safely"""
        async with self._lock:
            return len(self._items)

    async def get_latest_item_by_type(self, type_: str) -> datetime | None:
        """Get the datetime of the latest scheduled item of a specific type."""
        async with self._lock:
            latest = None
            for item in self._items:
                if item.type == type_ and (latest is None or item.datetime > latest):
                    latest = item.datetime
            return latest

    async def get_next_ready_item(self) -> tuple[str, str, str, Any] | None:
        """Get the next item that's ready to be processed (datetime <= now)"""
        now = datetime.now(UTC)
        async with self._lock:
            if self._items and self._items[0].datetime <= now:
                item = self._items.pop(0)
                return item.type, item.uniq_id, item.identifier, item.data
        return "", "", "", {}

    @property
    def items(self) -> list:
        """Get current items (for compatibility) - WARNING: Not thread-safe, use len() for count checks"""
        return self._items

    async def put(self, datetime_: datetime, type_: str, uniq_id: str | None = None,
                 identifier: str | None = None, data: Any = None):
        """Put item in the queue with priority sorting by datetime"""
        new_item = QueueItem(datetime_, type_, uniq_id, identifier, data)
        async with self._lock:
            self._insert_item_sorted(new_item)

    async def put_first(self, datetime_: datetime, type_: str, uniq_id: str | None = None,
                       identifier: str | None = None, data: Any = None):
        """Put item at the front of the queue"""
        new_item = QueueItem(datetime_, type_, uniq_id, identifier, data)
        async with self._lock:
            self._items.insert(0, new_item)

    async def schedule_presentation(self, effects):
        await self.put(datetime.now(UTC), QueueItemType.PRESENTATION, data=effects)

    async def recreate(self, status: str, uniq_id: str, incident_chain: list, chain_active_seconds: float = 0.0):
        """Recreate queue items for incident chain using relative seconds.

        Steps that are already queued for the incident keep their schedule, so repeated
        alerts for the same incident do not duplicate or postpone pending chain steps."""
        if status == 'firing' or status == 'unknown':
            now = datetime.now(UTC)
            async with self._lock:
                self._recreate_steps(uniq_id, incident_chain, chain_active_seconds, now)

    def _recreate_steps(self, uniq_id, steps, elapsed, now):
        queued_steps = {
            item.identifier for item in self._items
            if item.uniq_id == uniq_id and item.type == QueueItemType.CHAIN_STEP
        }
        for index, step in enumerate(steps):
            if step['done'] or index in queued_steps:
                continue
            schedule_at = now + timedelta(seconds=max(0, step['delay'] - elapsed))
            self._insert_item_sorted(QueueItem(schedule_at, QueueItemType.CHAIN_STEP, uniq_id, index, None))

    async def change_alert_freeze(
        self, incident: 'Incident', fingerprint: str, commit: Callable[[], bool | None], until: datetime | None = None,
    ) -> bool:
        """Wait for the queue before writing the snapshot. Apply its schedule without suspending."""
        async with self._lock:
            if commit() is False:
                return False
            uniq_id = incident.uniq_id
            self._delete_by_id_type_and_data_internal(uniq_id, QueueItemType.UNFREEZE_ALERT, fingerprint)
            if until is not None:
                self._insert_item_sorted(QueueItem(until, QueueItemType.UNFREEZE_ALERT, uniq_id, None, fingerprint))
            self._update_status_item(uniq_id, incident.status_update_datetime, incident.status)
            if incident.chain_is_active:
                now = datetime.now(UTC)
                self._recreate_steps(uniq_id, incident.chain_steps, incident.elapsed_chain_time(now), now)
        return True

    @classmethod
    async def recreate_queue(cls, incidents):
        """Recreate queue from existing incidents"""
        logger.info('Creating Queue')
        queue = cls()

        for uniq_id, incident in incidents.uniq_ids.items():
            if incident.is_frozen and incident.frozen_until:
                await queue.put(
                    incident.frozen_until,
                    QueueItemType.UNFREEZE,
                    uniq_id,
                    data=incident.frozen_until_source
                )
            elif not incident.is_frozen:
                elapsed = incident.chain_active_seconds
                if incident.chain_active_since is not None or incident.frozen_alerts:
                    elapsed = incident.elapsed_chain_time(datetime.now(UTC))
                await queue.recreate(
                    incident.status, uniq_id, incident.get_chain(), elapsed,
                )
            for alert in incident.frozen_alerts:
                await queue.put(alert['frozen_until'], QueueItemType.UNFREEZE_ALERT, uniq_id, data=alert['fingerprint'])
            if incident.status != 'deleted':
                await queue.put(incident.status_update_datetime, QueueItemType.UPDATE_STATUS, uniq_id)
            else:
                await queue.put_first(datetime.now(UTC), QueueItemType.STATUS_CHECK, uniq_id)

        return queue

    async def serialize(self) -> list:
        """Serialize queue items for API response"""
        async with self._lock:
            items_copy = self._items.copy()
        
        return [
            {
                'datetime': item.datetime,
                'type': item.type,
                'uniq_id': item.uniq_id,
                'identifier': item.identifier
            } for item in items_copy
        ]

    async def update(self, uniq_id: str, incident_status_change: datetime, status: str):
        """Update queue for incident status change"""
        async with self._lock:
            self._update_status_item(uniq_id, incident_status_change, status)

    def _update_status_item(self, uniq_id, deadline, status):
        self._delete_by_id_internal(uniq_id, delete_steps=status == 'resolved', delete_status=True)
        self._insert_item_sorted(QueueItem(deadline, QueueItemType.UPDATE_STATUS, uniq_id, None, None))

    def _delete_by_id_internal(self, uniq_id: str, delete_steps: bool = True, delete_status: bool = True):
        """Internal delete method that doesn't acquire lock"""
        self._items = [
            item for item in self._items
            if not (item.uniq_id == uniq_id and (
                (delete_steps and item.type == QueueItemType.CHAIN_STEP) or
                (delete_status and item.type == QueueItemType.UPDATE_STATUS)
            ))
        ]

    def _delete_by_id_and_type_internal(self, uniq_id: str, type_: str):
        """Internal delete by id and type method that doesn't acquire lock"""
        self._items = [
            item for item in self._items
            if not (item.uniq_id == uniq_id and item.type == type_)
        ]

    def _delete_by_id_type_and_data_internal(self, uniq_id: str, type_: str, data: Any):
        """Internal delete by id, type, and data method that doesn't acquire lock."""
        self._items = [
            item for item in self._items
            if not (item.uniq_id == uniq_id and item.type == type_ and item.data == data)
        ]

    def _delete_by_type_internal(self, type_: str):
        """Internal delete by type method that doesn't acquire lock."""
        self._items = [item for item in self._items if item.type != type_]

    def _insert_item_sorted(self, new_item: QueueItem):
        """Insert item in sorted order by datetime"""
        for i, item in enumerate(self._items):
            if new_item.datetime < item.datetime:
                self._items.insert(i, new_item)
                return
        self._items.append(new_item)
