from copy import deepcopy
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from jinja2 import TemplateError

from app.config.config import get_config
from app.http_client.errors import MESSENGER_TRANSPORT_ERRORS
from app.im.template import (
    incident_notifications_new_firing,
    incident_notifications_partial_resolved,
)
from app.incident.incident import Incident, IncidentConfig
from app.logging import logger
from app.queue.handlers.base_handler import BaseHandler
from app.time import unix_sleep_to_timedelta

if TYPE_CHECKING:
    from app.im.application import Application
    from app.incident.incidents import Incidents
    from app.inhibition.manager import InhibitionManager
    from app.maintenance.manager import MaintenanceManager
    from app.queue.queue import AsyncQueue
    from app.route.route import Route

class AlertHandler(BaseHandler):
    """
    AlertHandler class is responsible for handling the alert event.

    :param queue: AsyncQueue instance
    :param application: Application instance
    :param incidents: Incidents instance
    :param route: Route instance
    :param inhibition_manager: InhibitionManager instance for inhibition rule handling
    :param maintenance_manager: MaintenanceManager instance for time-bounded maintenance windows
    """
    __slots__ = ['inhibition_manager', 'maintenance_manager', 'route']

    def __init__(self, queue: 'AsyncQueue', application: 'Application', incidents: 'Incidents', route: 'Route',
                 inhibition_manager: 'InhibitionManager', maintenance_manager: 'MaintenanceManager'):
        super().__init__(queue, application, incidents)
        self.route = route
        self.inhibition_manager = inhibition_manager
        self.maintenance_manager = maintenance_manager

    async def handle(self, alert_state):
        incident_ = self.incidents.get(alert=alert_state)
        if incident_ is None:
            await self._handle_create(alert_state)
        else:
            await self._handle_update(incident_, alert_state)

    async def _handle_create(self, alert_state):
        config = get_config()

        channel_name, chain_name = self.route.get_route(alert_state)
        channel = self.app.channels[channel_name]

        status = alert_state['status']
        updated_datetime = datetime.now(UTC)
        timeout_value = config.incident.timeouts.get(status)
        status_update_datetime = datetime.now(UTC) + unix_sleep_to_timedelta(timeout_value)

        incident_config = IncidentConfig(
            application_type=self.app.type,
            application_url=self.app.url,
            application_team=self.app.team
        )
        incident_ = Incident(
            payload=alert_state,
            status=status,
            channel_id=channel['id'],
            config=incident_config,
            chain_steps=[],
            chain_enabled=True,
            status_enabled=True,
            updated=updated_datetime,
            status_update_datetime=status_update_datetime,
            assigned_user_id="",
            assigned_user="",
            assigned_fullname="",
            messenger_type=self.app.type,
            version=config.INCIDENT_ACTUAL_VERSION
        )

        will_match_maintenance = self.maintenance_manager.would_match_active_window(incident_)
        will_be_inhibited = self.inhibition_manager.would_be_inhibited(incident_)

        thread_id = await self._create_thread(incident_)
        if thread_id is None:
            logger.warning(
                "Incident creation aborted: failed to create thread",
                extra={'channel_id': incident_.channel_id, 'messenger': self.app.type},
            )
            return

        self.incidents.add(incident_)
        await self.inhibition_manager.process_incident(incident_)
        await self.maintenance_manager.process_incident(incident_)
        incident_.dump()

        if will_match_maintenance:
            logger.info("Incident created (maintenance)", extra={'uniq_id': incident_.uniq_id, 'link': incident_.link})
        elif will_be_inhibited:
            logger.info("Incident created (inhibited)", extra={'uniq_id': incident_.uniq_id, 'link': incident_.link})
        else:
            logger.info("Incident created", extra={'uniq_id': incident_.uniq_id, 'link': incident_.link})

        await self.queue.update(incident_.uniq_id, incident_.status_update_datetime, incident_.status)

        if not incident_.chain_steps:
            incident_.generate_chain(self.app.chains, chain_name)
        if not (will_be_inhibited or will_match_maintenance) and incident_.chain_is_active:
            await self.queue.recreate(
                incident_.status, incident_.uniq_id, incident_.get_chain(), incident_.chain_active_seconds,
            )

    async def _handle_update(self, incident_, alert_state):
        config = get_config()

        if incident_.is_frozen and incident_.status in ['closed', 'deleted']:
            logger.debug("Ignoring alert for frozen incident", extra={'uniq_id': incident_.uniq_id})
            return

        prev_status = incident_.status
        previous_payload = deepcopy(incident_.payload)
        effective_status = incident_.effective_status(alert_state)
        is_new_firing_alerts_added, is_some_firing_alerts_removed = self._check_alert_changes(config, incident_, alert_state)

        is_status_updated, is_state_updated = await self._update_webhook_state(
            incident_, alert_state, effective_status,
        )

        status = incident_.status
        updated = incident_.updated
        scheduled_from = datetime.now(UTC)
        await self.queue.update(incident_.uniq_id, incident_.status_update_datetime, status)
        await self._handle_inhibition_state_change(incident_, prev_status)
        if self._status_is_current(incident_, status, updated):
            await self._schedule_active_chain(incident_, scheduled_from)

        if is_state_updated or is_status_updated:
            notify_status = is_status_updated and self._status_is_current(incident_, status, updated)
            await self.app.update(
                incident_, incident_.status, alert_state, notify_status,
                previous_payload=previous_payload,
            )

        should_notify = (
            (is_new_firing_alerts_added or is_some_firing_alerts_removed)
            and previous_payload.get('status') == alert_state['status'] == 'firing'
            and (prev_status == incident_.status == 'firing' or prev_status == 'resolved' or incident_.frozen_alerts)
            and self.app.provider.descriptor.messaging_enabled
            and not incident_.is_frozen
        )
        if should_notify and is_new_firing_alerts_added:
            await self._notify_alert_change(
                incident_, incident_notifications_new_firing, 'new alerts firing',
                alert_state, previous_payload,
            )
        if should_notify and is_some_firing_alerts_removed:
            await self._notify_alert_change(
                incident_, incident_notifications_partial_resolved, 'some alerts resolved',
                alert_state, previous_payload,
            )

    async def _update_webhook_state(
        self, incident_: Incident, alert_state: dict, effective_status: str,
    ) -> tuple[bool, bool]:
        if effective_status == 'firing' and incident_.needs_chain_on_refire:
            _, chain_name = self.route.get_route(alert_state)
            return incident_.update_state(alert_state, chains=self.app.chains, chain_name=chain_name)

        if effective_status == 'resolved' and incident_.frozen_alerts and incident_.chain_is_active:
            elapsed = await self.queue.active_chain_seconds(incident_)
            return incident_.update_state(alert_state, chain_active_seconds=elapsed)

        return incident_.update_state(alert_state)

    async def apply_alert_freeze_change(self, incident_: Incident, prev_status: str):
        """Synchronize the status and escalation schedule before refreshing messages."""
        status = incident_.status
        updated = incident_.updated
        if status in incident_.ALERT_FREEZE_STATUSES:
            await self.queue.update(incident_.uniq_id, incident_.status_update_datetime, status)
            if status != prev_status:
                logger.info("Status updated", extra={'uniq_id': incident_.uniq_id, 'status': status})
                await self._handle_inhibition_state_change(incident_, prev_status)
                if status == 'firing' and self._status_is_current(incident_, status, updated):
                    await self._schedule_active_chain(incident_, updated)

        try:
            if status != prev_status and self._status_is_current(incident_, status, updated) and not incident_.is_frozen:
                await self.app.update(incident_, status, incident_.payload, True, previous_payload=incident_.payload)
            else:
                await self.app.update_incident_message(incident_)
        except MESSENGER_TRANSPORT_ERRORS + (RuntimeError, TemplateError) as error:
            logger.warning("Failed to refresh alert freeze message",
                           extra={'uniq_id': incident_.uniq_id, 'error': str(error)})

    @staticmethod
    def _status_is_current(incident: Incident, status: str, updated: datetime) -> bool:
        return status == incident.status and updated == incident.updated

    async def _schedule_active_chain(self, incident_: Incident, scheduled_from: datetime):
        if incident_.chain_is_active:
            elapsed = incident_.chain_active_seconds + max(0, (datetime.now(UTC) - scheduled_from).total_seconds())
            await self.queue.recreate(
                incident_.status, incident_.uniq_id, incident_.get_chain(), elapsed,
            )

    @staticmethod
    def _check_alert_changes(config, incident_, alert_state):
        """Check if new alerts are firing or some alerts resolved."""
        is_new_firing = config.incident.notifications.new_firing and incident_.is_new_firing_alerts_added(alert_state)
        is_some_resolved = config.incident.notifications.partial_resolved and incident_.is_some_firing_alerts_removed(alert_state)
        return is_new_firing, is_some_resolved

    async def _handle_inhibition_state_change(self, incident_, prev_status):
        """Handle inhibition and maintenance manager updates based on status change."""
        if incident_.status == 'resolved':
            await self.inhibition_manager.handle_resolved(incident_)
        elif incident_.status == 'firing' and prev_status != 'firing':
            await self.inhibition_manager.process_incident(incident_)
            await self.maintenance_manager.process_incident(incident_)

    async def _notify_alert_change(self, incident_, templates, log_message, payload, previous_payload):
        header = self.app.notification_header(incident_)
        text = self.app.notification_template(templates[self.app.type]).form_notification(
            payload=payload,
            previous_payload=previous_payload,
            incident=incident_.serialize(),
        )
        await self.app._post_notification(incident_, header, text)
        logger.info(f'Incident updated with {log_message}', extra={'uniq_id': incident_.uniq_id})

    async def _create_thread(self, incident_):
        body, header, status_icons = self.app.form_body_header_status_icons(incident_)
        thread_id = await self.app.create_incident_message(incident_, body, header, status_icons)
        if not thread_id or thread_id == 'None/None':
            return None
        incident_.ts = thread_id
        incident_.link = incident_.generate_link(self.app.public_url)
        return thread_id
