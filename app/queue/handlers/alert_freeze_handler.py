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
    AlertHandler synchronizes the queue and applies effects after the local state change.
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
        if (incident.status not in incident.ALERT_FREEZE_STATUSES
                or alert is None or incident.get_frozen_alert(fingerprint) is not None):
            return False

        previous_status = incident.status
        had_frozen_alerts = bool(incident.frozen_alerts)
        chain_active_seconds = None
        if incident.chain_is_active and alert.get('status') == 'firing':
            chain_active_seconds = await self.queue.active_chain_seconds(incident)

        incident.freeze_alert(alert, until, frozen_by, persist=False)
        incident.save_alert_freeze_change(had_frozen_alerts, chain_active_seconds=chain_active_seconds)
        await self.queue.put(until, QueueItemType.UNFREEZE_ALERT, incident.uniq_id, data=fingerprint)
        await self.alert_handler.apply_alert_freeze_change(incident, previous_status)
        return True

    async def unfreeze(self, incident: 'Incident', fingerprint: str) -> bool:
        previous_status = incident.status
        chain_name = None
        if previous_status == 'resolved' and incident.chain_enabled and not incident.chain_steps:
            _, chain_name = self.alert_handler.route.get_route(incident.payload)
        if not incident.unfreeze_alert(fingerprint, persist=False):
            return False

        incident.save_alert_freeze_change(True, chains=self.app.chains, chain_name=chain_name)
        await self.queue.delete_by_id_type_and_data(incident.uniq_id, QueueItemType.UNFREEZE_ALERT, fingerprint)
        await self.alert_handler.apply_alert_freeze_change(incident, previous_status)
        return True
