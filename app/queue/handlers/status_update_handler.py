from copy import deepcopy
from datetime import UTC, datetime

from app.logging import logger
from app.queue.constants import QueueItemType
from app.queue.handlers.base_handler import BaseHandler


class StatusUpdateHandler(BaseHandler):
    """
    StatusUpdateHandler class is responsible for handling the status update event.
    Does NOT handle deletion or file removal - that's delegated to StatusCheckHandler.
    """
    
    def __init__(self, queue, application, incidents, inhibition_manager):
        super().__init__(queue, application, incidents)
        self.inhibition_manager = inhibition_manager
    
    async def handle(self, uniq_id):
        incident = self.incidents.uniq_ids.get(uniq_id)
        if incident is None:
            return

        new_status = incident.next_status[incident.status]
        if new_status == 'closed' and incident.frozen_alerts:
            # Frozen alerts keep the incident open; their unfreeze reschedules the status change.
            logger.debug("Incident kept open by frozen alerts", extra={'uniq_id': incident.uniq_id})
            return
        if (incident.status in ('resolved', 'unknown') and incident.payload.get('status') == 'firing'
                and incident.status_update_datetime > datetime.now(UTC)):
            # An alert freeze change may have replaced a dequeued firing deadline with retention.
            return

        previous_payload = deepcopy(incident.payload)
        status_updated = incident.update_status(new_status)

        if status_updated:
            logger.info("Status updated", extra={'uniq_id': incident.uniq_id, 'status': new_status})

        if incident.status == 'closed':
            await self.inhibition_manager.handle_closed(incident)

        if incident.status != 'deleted':
            await self.app.update(
                incident, incident.status, incident.payload,
                status_updated,
                previous_payload=previous_payload,
            )

        if incident.status == 'unknown':
            await self.queue.update(uniq_id, incident.status_update_datetime, incident.status)
        elif incident.status == 'closed':
            await self.queue.update(uniq_id, incident.status_update_datetime, incident.status)
            await self.queue.delete_by_id(uniq_id, delete_steps=True, delete_status=False)
        
        await self.queue.put_first(datetime.now(UTC), QueueItemType.STATUS_CHECK, uniq_id)
