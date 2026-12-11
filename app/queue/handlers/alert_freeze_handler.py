from datetime import UTC, datetime, timedelta
from functools import partial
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

        try:
            await self.unfreeze(incident, fingerprint)
        except OSError:
            if incident.get_frozen_alert(fingerprint) is frozen:
                # The queue already removed the event. Retry a failed storage commit.
                await self.queue.put(
                    datetime.now(UTC) + timedelta(seconds=1), QueueItemType.UNFREEZE_ALERT,
                    uniq_id, data=fingerprint,
                )
            raise

    async def freeze(self, incident: 'Incident', fingerprint: str, until: datetime, frozen_by: str = '') -> bool:
        alert = incident.get_alert(fingerprint)
        if (incident.status not in incident.ALERT_FREEZE_STATUSES
                or alert is None or incident.get_frozen_alert(fingerprint) is not None):
            return False

        previous_status = incident.status
        await self.queue.change_alert_freeze(
            incident, fingerprint, partial(incident.freeze_alert, alert, until, frozen_by), until,
        )
        await self.alert_handler.apply_alert_freeze_change(incident, previous_status)
        return True

    async def unfreeze(self, incident: 'Incident', fingerprint: str) -> bool:
        previous_status = incident.status
        chain_name = None
        if previous_status == 'resolved' and incident.chain_enabled and not incident.chain_steps:
            _, chain_name = self.alert_handler.route.get_route(incident.payload)
        commit = partial(incident.unfreeze_alert, fingerprint, chains=self.app.chains, chain_name=chain_name)
        if not await self.queue.change_alert_freeze(incident, fingerprint, commit):
            return False

        await self.alert_handler.apply_alert_freeze_change(incident, previous_status)
        return True
