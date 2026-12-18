from app.http_client.errors import MESSENGER_TRANSPORT_ERRORS
from app.im.template import chain_step_webhook, chain_template_context
from app.logging import logger
from app.queue.handlers.base_handler import BaseHandler


class StepHandler(BaseHandler):
    """
    StepHandler class is responsible for handling the step event.

    :param queue: AsyncQueue instance
    :param application: Application instance
    :param incidents: Incidents instance
    :param webhooks: Webhooks instance
    """
    __slots__ = ['application', 'incidents', 'queue', 'webhooks']

    def __init__(self, queue, application, incidents, webhooks):
        super().__init__(queue, application, incidents)
        self.webhooks = webhooks

    async def handle(self, uniq_id, identifier):
        incident = self.incidents.uniq_ids[uniq_id]

        if not incident.chain_is_active:
            logger.debug("Incident chain inactive, skipping step", extra={'uniq_id': incident.uniq_id})
            return

        if not incident.ts:
            logger.debug("Incident has no thread, skipping chain step", extra={'uniq_id': incident.uniq_id})
            return

        if not 0 <= identifier < len(incident.chain_steps):
            return

        step = incident.chain_steps[identifier]
        if step['done']:
            logger.debug("Chain step already done, skipping", extra={'uniq_id': incident.uniq_id, 'step': identifier})
            return

        if step['name'] != 'webhook':
            try:
                r_code = await self.app.notify(incident, step)
            except MESSENGER_TRANSPORT_ERRORS:
                incident.record_event('chain_step', {step['name']: step['value']}, result='error')
                incident.dump()
                raise
            if self._is_current_step(incident, identifier, step):
                incident.chain_update(identifier, done=True, result=r_code)
            return

        webhook_name = step['value']
        webhook = self.webhooks.get(webhook_name)

        if webhook is not None:
            result, r_code = await webhook.push(incident)
            if not self._is_current_step(incident, identifier, step):
                return
            incident.chain_update(identifier, done=True, result=r_code, status=result)
            extra = {'uniq_id': incident.uniq_id, 'webhook': webhook_name, 'response': r_code}
            if result == 'ok':
                logger.info("Webhook sent", extra=extra)
            else:
                logger.warning("Webhook failed", extra=extra)
        else:
            incident.chain_update(identifier, done=True, result=None)
            logger.warning("Webhook undefined", extra={'uniq_id': incident.uniq_id, 'webhook': webhook_name})

        text = self.app.notification_template(chain_step_webhook[self.app.type]).form_notification(
            **chain_template_context(self.app, incident, step)
        )
        await self.app._post_notification(incident, self.app.notification_header(incident), text)

    @staticmethod
    def _is_current_step(incident, identifier, step):
        return identifier < len(incident.chain_steps) and incident.chain_steps[identifier] is step
