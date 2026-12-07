"""Instant messaging templates for notifications and messages."""
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from app.incident.freeze import MAINTENANCE_PARENT_SENTINEL
from app.jinja_template import JinjaTemplate

if TYPE_CHECKING:
    from app.incident.incident import Incident

class ProviderTemplates(dict):
    def __init__(self, name):
        super().__init__()
        self.name = name

    def __missing__(self, messenger):
        from app.im.registry import get_provider_registry
        registration = get_provider_registry().resolve(messenger)
        if registration.template_source is None:
            raise KeyError(f'{messenger} has no notification templates')
        try:
            source = Path('thread_templates', f'{messenger}_{self.name}.j2').read_text(encoding='utf-8')
        except FileNotFoundError:
            source = registration.template_source(self.name)
        self[messenger] = source
        return source


def template_users(messenger) -> dict:
    return {
        config_name: messenger.users.get(config_name)
        for config_name in messenger._users_config
    }


def chain_template_context(messenger, incident: 'Incident', step: dict) -> dict:
    return {
        'step': step,
        'incident': incident.serialize(),
        'users': template_users(messenger),
        'user_groups': messenger.user_groups,
        'groups': messenger.groups,
        'webhooks': messenger.webhooks,
    }


def assignment_template_context(messenger, incident: 'Incident', ui_user=None) -> dict:
    return {
        'incident': incident.serialize(),
        'users': template_users(messenger),
        'ui_user': ui_user,
    }


_FRACTION_RE = re.compile(r'(\.\d{6})\d+')
_DURATION_UNITS = (('d', 86400), ('h', 3600), ('m', 60), ('s', 1))


def _parse_alert_time(value) -> datetime | None:
    """Parse an Alertmanager timestamp (RFC 3339, up to nanoseconds); zero or invalid time gives None."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(_FRACTION_RE.sub(r'\1', value).replace('Z', '+00:00'))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed if parsed.year > 1970 else None


def format_duration(seconds: float) -> str:
    """Human-readable duration with the two largest units: 45s, 12m, 1h 23m, 2d 3h."""
    seconds = max(int(seconds), 0)
    for index, (unit, size) in enumerate(_DURATION_UNITS):
        if seconds >= size or unit == 's':
            value, rest = divmod(seconds, size)
            text = f'{value}{unit}'
            if unit in ('d', 'h'):
                next_unit, next_size = _DURATION_UNITS[index + 1]
                if rest // next_size:
                    text += f' {rest // next_size}{next_unit}'
            return text


def firing_duration(payload) -> str | None:
    """How long the alerts were firing: earliest startsAt to latest endsAt (or now)."""
    alerts = (payload or {}).get('alerts') or []
    starts = [t for t in (_parse_alert_time(a.get('startsAt')) for a in alerts) if t]
    if not starts:
        return None
    start = min(starts)
    ends = [t for t in (_parse_alert_time(a.get('endsAt')) for a in alerts) if t and t >= start]
    end = max(ends) if ends else datetime.now(UTC)
    return format_duration((end - start).total_seconds())


def status_update_template_context(messenger, incident: 'Incident', payload, previous_payload) -> dict:
    serialized = incident.serialize()
    return {
        'payload': payload,
        'previous_payload': previous_payload,
        'incident': serialized,
        'users': template_users(messenger),
        'firing_duration': firing_duration(payload) if serialized.get('status') == 'resolved' else None,
    }


def freeze_template_context(incident: 'Incident', ui_user=None) -> dict:
    return {
        'incident': incident.serialize(),
        'parents': JinjaTemplate.related_incidents(incident.parents, skip=(MAINTENANCE_PARENT_SENTINEL,)),
        'childs': JinjaTemplate.related_incidents(incident.childs),
        'ui_user': ui_user,
    }


chain_step_user = ProviderTemplates('chain_step_user')
chain_step_user_group = ProviderTemplates('chain_step_user_group')
chain_step_group = ProviderTemplates('chain_step_group')
chain_step_webhook = ProviderTemplates('chain_step_webhook')
incident_notifications_assignment = ProviderTemplates('incident_notifications_assignment')
incident_notifications_status_update = ProviderTemplates('incident_notifications_status_update')
incident_notifications_new_firing = ProviderTemplates('incident_notifications_new_firing')
incident_notifications_partial_resolved = ProviderTemplates('incident_notifications_partial_resolved')
incident_notifications_freeze = ProviderTemplates('incident_notifications_freeze')
incident_notifications_unfreeze = ProviderTemplates('incident_notifications_unfreeze')
