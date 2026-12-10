from datetime import UTC, datetime
from typing import TYPE_CHECKING

from app.logging import logger
from app.queue.constants import QueueItemType
from app.queue.handlers.base_handler import BaseHandler

if TYPE_CHECKING:
    from app.incident.incident import Incident
    from app.queue.handlers.alert_handler import AlertHandler


class AlertFreezeHandler(BaseHandler):
    """
    Freezes and unfreezes single alerts inside an incident and handles freeze expiry.
    The status change that follows is applied by AlertHandler.
    """
    __slots__ = ['alert_handler']

    def __init__(self, queue, application, incidents, alert_handler: 'AlertHandler'):
        super().__init__(queue, application, incidents)
        self.alert_handler = alert_handler

    async def handle(self, uniq_id: str, fingerprint: str):
        """Unfreeze an alert whose freeze expired."""
        incident = self.incidents.uniq_ids.get(uniq_id)
        if incident is None:
            logger.warning("Incident not found for alert unfreeze", extra={'uniq_id': uniq_id})
            return

        frozen = incident.get_frozen_alert(fingerprint)
        if frozen is None or frozen['frozen_until'] > datetime.now(UTC):
            logger.info("Ignoring stale alert unfreeze event", extra={'uniq_id': uniq_id, 'fingerprint': fingerprint})
            return

        await self.unfreeze(incident, fingerprint)

    async def freeze(self, incident: 'Incident', fingerprint: str, until: datetime, frozen_by: str = '') -> bool:
        alert = incident.get_alert(fingerprint)
        if alert is None or incident.get_frozen_alert(fingerprint) is not None:
            return False

        incident.freeze_alert(alert, until, frozen_by)
        await self.queue.put(until, QueueItemType.UNFREEZE_ALERT, incident.uniq_id, data=fingerprint)
        await self.alert_handler.apply_alert_freeze_change(incident)
        return True

    async def unfreeze(self, incident: 'Incident', fingerprint: str) -> bool:
        if not incident.unfreeze_alert(fingerprint):
            return False

        await self.queue.delete_by_id_type_and_data(incident.uniq_id, QueueItemType.UNFREEZE_ALERT, fingerprint)
        await self.alert_handler.apply_alert_freeze_change(incident)
        return True
