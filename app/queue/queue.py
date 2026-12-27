import asyncio
from collections import namedtuple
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

    async def active_chain_seconds(self, incident: 'Incident') -> float | None:
        """Recover the active time from a scheduled step before pausing the chain."""
        async with self._lock:
            now = datetime.now(UTC)
            for item in reversed(self._items):
                if (item.uniq_id == incident.uniq_id and item.type == QueueItemType.CHAIN_STEP
                        and 0 <= item.identifier < len(incident.chain_steps)):
                    step = incident.chain_steps[item.identifier]
                    if not step['done']:
                        remaining = (item.datetime - now).total_seconds()
                        return max(incident.chain_active_seconds, step['delay'] - remaining)
        return None

    async def recreate(self, status: str, uniq_id: str, incident_chain: list, chain_active_seconds: float = 0.0):
        """Recreate queue items for incident chain using relative seconds.

        Steps that are already queued for the incident keep their schedule, so repeated
        alerts for the same incident do not duplicate or postpone pending chain steps."""
        if status == 'firing' or status == 'unknown':
            now = datetime.now(UTC)
            async with self._lock:
                queued_steps = {
                    item.identifier for item in self._items
                    if item.uniq_id == uniq_id and item.type == QueueItemType.CHAIN_STEP
                }
                for i, s in enumerate(incident_chain):
                    if s['done'] or i in queued_steps:
                        continue
                    remaining = s['delay'] - chain_active_seconds
                    schedule_at = now + timedelta(seconds=max(0, remaining))
                    self._insert_item_sorted(QueueItem(schedule_at, QueueItemType.CHAIN_STEP, uniq_id, i, None))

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
                await queue.recreate(incident.status, uniq_id, incident.get_chain(), incident.chain_active_seconds)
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
            if status == 'resolved':
                self._delete_by_id_internal(uniq_id, delete_steps=True, delete_status=False)
            self._delete_by_id_internal(uniq_id, delete_steps=False, delete_status=True)
            
            new_item = QueueItem(incident_status_change, QueueItemType.UPDATE_STATUS, uniq_id, None, None)
            self._insert_item_sorted(new_item)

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
