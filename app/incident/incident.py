import asyncio
import json
import uuid
from dataclasses import KW_ONLY, dataclass, field, fields
from datetime import UTC, datetime
from typing import TYPE_CHECKING, ClassVar

import yaml

from app.config.config import get_config
from app.config.environment import get_environment_config
from app.im.chain.conditions import matches_step
from app.im.chain.filter_steps import get_step_type_and_value
from app.im.chain.ui_chains_store import ui_chains_store
from app.im.channel_manager import ChannelManager
from app.incident.freeze import MAINTENANCE_PARENT_SENTINEL, FreezeSource
from app.logging import logger
from app.queue.constants import QueueItemType
from app.storage import get_storage
from app.time import unix_sleep_to_timedelta
from app.tools import NoAliasDumper
from app.ui.websocket import incident_ws
from app.utils import filter_dict_keys, get_attr_by_key_chain, normalize_param

if TYPE_CHECKING:
    from app.queue.queue import AsyncQueue

_RUNTIME = {'runtime': True}


@dataclass
class IncidentConfig:
    application_type: str
    application_url: str
    application_team: str


@dataclass
class Incident:
    # --- Serializable fields ---
    payload: dict
    status: str
    channel_id: str
    status_update_datetime: datetime
    assigned_user_id: str
    assigned_user: str
    assigned_fullname: str
    messenger_type: str
    _: KW_ONLY
    chain_steps: list[dict] = field(default_factory=list)
    chain_enabled: bool = False
    status_enabled: bool = False
    updated: datetime = field(default_factory=lambda: datetime.now(UTC))
    created: datetime = field(default_factory=lambda: datetime.now(UTC))
    version: str = get_config().INCIDENT_ACTUAL_VERSION
    uniq_id: str = field(default='')
    uuid: str = field(init=False)
    ts: str = field(default='')
    link: str = field(default='')
    task_link: str = field(default='')
    closed: datetime | None = field(default=None)
    frozen_until: datetime | None = field(default=None)
    frozen_until_source: str | None = field(default=None)
    chain_active_seconds: float = 0.0
    childs: list[str] = field(default_factory=list)  # Target incident uniq_ids that this incident inhibits
    parents: list[str] = field(default_factory=list)  # Source incident uniq_ids that inhibit this incident
    # Alerts frozen inside the incident: {fingerprint, labels, frozen_until, frozen_by}
    frozen_alerts: list[dict] = field(default_factory=list)
    history: list[dict] = field(init=False)

    # --- Runtime fields ---
    config: IncidentConfig = field(metadata=_RUNTIME)
    task_creation_in_progress: bool = field(default=False, metadata=_RUNTIME)

    # Computed values included in dump()/serialize()
    _COMPUTED_SERIALIZABLE: ClassVar[tuple[str, ...]] = (
        'channel_name',
        'frozen_by_inhibition',
        'frozen_by_maintenance',
        'is_frozen',
    )

    ALERT_FREEZE_STATUSES: ClassVar[tuple[str, ...]] = ('firing', 'unknown', 'resolved')

    next_status: ClassVar[dict[str, str]] = {
        'firing': 'unknown',
        'unknown': 'closed',
        'resolved': 'closed',
        'closed': 'deleted'
    }

    def __post_init__(self):
        if not self.created:
            self.created = datetime.now(UTC)
        self.history = [{'datetime': self.created, 'type': 'status', 'value': self.status}]
        self.uuid = self.gen_uuid(self.payload.get('groupLabels'))
        if not self.uniq_id:
            self.uniq_id = self.gen_uniq_id(self.payload.get('groupLabels'), self.created)

    def record_event(self, event_type: str, value: str | int | dict | None, *,
                     user: str | int | None = None, result: str | None = None):
        event: dict = {'datetime': datetime.now(UTC), 'type': event_type, 'value': value}
        if user is not None and user != '':
            event['user'] = user
        if result is not None:
            event['result'] = result
        self.history.append(event)

    @property
    def chain_running(self) -> bool:
        return (
            self.chain_enabled and not self.is_frozen and self.status in ('firing', 'unknown')
            and any(not step['done'] for step in self.chain_steps)
        )

    @property
    def channel_name(self) -> str | None:
        return ChannelManager().get_channel_name_by_id(self.channel_id)

    @property
    def frozen_by_maintenance(self) -> bool:
        return MAINTENANCE_PARENT_SENTINEL in self.parents

    @property
    def frozen_by_inhibition(self) -> bool:
        return any(parent != MAINTENANCE_PARENT_SENTINEL for parent in self.parents)

    @property
    def is_frozen(self) -> bool:
        return self.frozen_until is not None or len(self.parents) > 0

    @property
    def chain_is_active(self) -> bool:
        return self.chain_enabled and not self.is_frozen and self.status in ('firing', 'unknown')

    @property
    def needs_chain_on_refire(self) -> bool:
        return self.status == 'resolved' and self.chain_enabled and not self.chain_steps

    @property
    def frozen_fingerprints(self) -> set[str]:
        return {alert['fingerprint'] for alert in self.frozen_alerts}

    def get_frozen_alert(self, fingerprint: str) -> dict | None:
        return next((alert for alert in self.frozen_alerts if alert['fingerprint'] == fingerprint), None)

    def get_alert(self, fingerprint: str) -> dict | None:
        return next(
            (alert for alert in self.payload.get('alerts', []) if alert.get('fingerprint') == fingerprint), None,
        )

    def effective_status(self, alert_state: dict) -> str:
        """Status of the alert group with frozen alerts left out: firing only while a non-frozen alert fires."""
        status = alert_state['status']
        if status != 'firing' or not self.frozen_alerts:
            return status
        frozen = self.frozen_fingerprints
        if any(alert.get('status') == 'firing' and alert.get('fingerprint') not in frozen
               for alert in alert_state.get('alerts', [])):
            return 'firing'
        return 'resolved'

    def freeze_alert(self, alert: dict, until: datetime, frozen_by: str = '', *, persist: bool = True):
        self.frozen_alerts.append({
            'fingerprint': alert['fingerprint'],
            'labels': dict(alert.get('labels', {})),
            'frozen_until': until,
            'frozen_by': frozen_by,
        })
        if persist:
            self.dump()
        logger.info("Alert frozen", extra={'uniq_id': self.uniq_id, 'fingerprint': alert['fingerprint'],
                                           'frozen_until': until})

    def unfreeze_alert(self, fingerprint: str, *, persist: bool = True) -> bool:
        alert = self.get_frozen_alert(fingerprint)
        if alert is None:
            return False
        self.frozen_alerts.remove(alert)
        if persist:
            self.dump()
        logger.info("Alert unfrozen", extra={'uniq_id': self.uniq_id, 'fingerprint': fingerprint})
        return True

    def save_alert_freeze_change(
        self, had_frozen_alerts: bool, *, chains=None, chain_name=None, chain_active_seconds: float | None = None,
    ):
        """Persist the new freeze list together with its status and deadline."""
        if self.status not in self.ALERT_FREEZE_STATUSES:
            self.dump()
            return

        now = datetime.now(UTC)
        new_status = self._status_after_alert_freeze(had_frozen_alerts, now)

        if new_status == 'resolved':
            self._pause_alert_chain(chain_active_seconds)
        self._prepare_refiring_chain(new_status, chains, chain_name)
        self._change_status(new_status, now)
        self.dump()

    def _status_after_alert_freeze(self, had_frozen_alerts: bool, now: datetime) -> str:
        new_status = self.effective_status(self.payload)
        if self.payload['status'] != 'firing':
            return new_status

        # Resolved and unknown incidents without a firing deadline use the timer for retention.
        missing_firing_deadline = self.status == 'unknown' or (
            self.status == 'resolved' and not had_frozen_alerts
        )
        stale = missing_firing_deadline or (self.status == 'resolved' and self.status_update_datetime <= now)
        if stale and new_status == 'firing':
            if self.status != 'unknown':
                self._schedule_status_change_by_timeout('unknown', now)
            return 'unknown'

        if new_status == 'resolved':
            if not self.frozen_alerts:
                self._schedule_status_change_by_timeout('resolved', now)
            elif missing_firing_deadline:
                self.status_update_datetime = now
        return new_status

    def generate_link(self, public_url) -> str:
        from app.im.application import Application
        link = Application.get_incident_link(
            self.config.application_type, self.channel_id, self.ts, public_url, self.config.application_team,
        )
        if link is not None:
            return link
        return ''

    def _resolve_chain_steps(self, chains, chain_name):
        chain = chains.get(chain_name)
        if chain is not None:
            try:
                return chain.steps
            except AttributeError:
                logger.error(f'Chain {chain_name} does not have steps attribute')
                return None
        messenger_chains = get_config().messenger.chains
        if messenger_chains:
            chain_config = messenger_chains.get(chain_name)
            if isinstance(chain_config, dict) and chain_config.get("type") == "ui":
                return ui_chains_store.get_steps_for_now(chain_name)
        logger.warning("Chain not found", extra={'chain': chain_name})
        return None

    def generate_chain(self, chains, chain_name=None, *, persist: bool = True):
        if chain_name is None:
            return

        steps = self._resolve_chain_steps(chains, chain_name)
        if steps is None:
            return
            
        if not steps:
            logger.debug("Chain has no steps", extra={'chain': chain_name})
            return

        steps = self._unchain(chains, steps)

        cumulative_delay = 0.0
        for index, step in enumerate(steps):
            type_, value = self._get_step_type_and_value(step)
            if type_ == 'wait':
                cumulative_delay += unix_sleep_to_timedelta(value).total_seconds()
            else:
                self.chain_put(index=index, delay=cumulative_delay, name=type_, value=value)
        self.chain_active_seconds = 0.0
        if self.chain_running:
            self.record_event('chain', 'start')
        if persist:
            self.dump()

    def release(self, user_id=None):
        if self.assigned_user_id:
            self.record_event('assign', None, user=user_id)
        if self.chain_steps:
            self.record_event('chain', 'reset', user=user_id)
        self.chain_steps = []
        self.chain_active_seconds = 0.0
        self.assigned_user_id = ""
        self.assigned_user = ""
        self.assigned_fullname = ""
        self.chain_enabled = True
        self.dump()

    def _record_freeze(self, reason, user_id=None):
        self.record_event('freeze', reason, user=user_id)
        if self.chain_running:
            self.record_event('chain', 'stop', user=user_id)

    def _record_unfreeze(self, user_id=None):
        if not self.is_frozen:
            self.record_event('freeze', None, user=user_id)
            if self.chain_running:
                self.record_event('chain', 'start')

    def freeze(self, until: datetime, source: FreezeSource, user_id=None):
        """Freeze the incident until the specified datetime (preserves underlying status) and disable chains.
        Assignee fields are kept: a manual freeze assigns the user beforehand with the messenger name."""
        if not self._alert_freeze_keeps_chain_paused():
            self.accumulate_chain_time(self.updated)
        if source == FreezeSource.TIME and (self.frozen_until != until or self.frozen_until_source != source.value):
            self._record_freeze('manual', user_id)
        elif source == FreezeSource.MAINTENANCE and not self.frozen_by_maintenance:
            self._record_freeze('by_maintenance')
        self.frozen_until = until
        self.frozen_until_source = source.value
        self.chain_enabled = False
        self.dump()
        logger.info("Incident frozen", extra={'uniq_id': self.uniq_id, 'frozen_until': until})

    def unfreeze(self, user_id=None):
        """Clear all freeze sources."""
        if not self.is_frozen:
            return
        self.frozen_until = None
        self.frozen_until_source = None
        self.parents = []
        self._record_unfreeze(user_id)
        self.dump()
        logger.info("Incident unfrozen", extra={'uniq_id': self.uniq_id})

    def clear_time_freeze(self):
        """Clear only time-based freeze state, preserving parent-based freezes."""
        if self.frozen_until is None:
            return
        self.frozen_until = None
        self.frozen_until_source = None
        self._record_unfreeze()
        self.dump()
        logger.info("Incident time freeze cleared", extra={'uniq_id': self.uniq_id})

    def remove_freeze_parent(self, parent: str):
        if parent in self.parents:
            self.parents.remove(parent)
            self._record_unfreeze()
            self.dump()
            logger.info("Incident freeze parent removed", extra={'uniq_id': self.uniq_id, 'parent': parent})

    def set_maintenance_parent(self):
        if MAINTENANCE_PARENT_SENTINEL not in self.parents:
            self._record_freeze('by_maintenance')
            self.parents.append(MAINTENANCE_PARENT_SENTINEL)
        self.dump()

    def freeze_by_inhibition(self, parent: str):
        if not self.frozen_by_inhibition:
            self._record_freeze('by_inhibit')
        self.parents.append(parent)
        if not self._alert_freeze_keeps_chain_paused():
            self.accumulate_chain_time(self.updated)
        self.dump()
        logger.info("Incident frozen by inhibition", extra={'uniq_id': self.uniq_id})

    def can_manual_unfreeze(self) -> bool:
        return (
            self.frozen_until is not None
            and self.frozen_until_source == FreezeSource.TIME.value
            and len(self.parents) == 0
        )

    def accumulate_chain_time(self, updated):
        """Accumulate chain active time from self.updated until now. Updates self.updated.
        Must be called before any state change that affects chain activity."""
        now = datetime.now(UTC)
        delta = (now - updated).total_seconds()
        if delta > 0:
            self.chain_active_seconds += delta

    def get_chain(self) -> list[dict]:
        if not self.chain_enabled:
            return []
        return self.chain_steps

    def chain_put(self, index: int, delay: float, name: str, value: str):
        self.chain_steps.insert(index, {
            'delay': delay,
            'name': name,
            'value': value,
            'done': False,
            'result': None,
            'status': None,
        })

    def chain_update(self, index: int, done: bool, result, status=None):
        step = self.chain_steps[index]
        completed = done and not step['done']
        step['done'] = done
        step['result'] = result
        if status is not None:
            step['status'] = status
        if completed and step['name'] in ('user', 'group', 'user_group', 'webhook'):
            ok = status in (None, 'ok') and isinstance(result, int) and 200 <= result < 300
            self.record_event('chain_step', {step['name']: step['value']}, result='ok' if ok else 'error')
            if all(item['done'] for item in self.chain_steps):
                self.record_event('chain', 'finish')
        self.dump()

    @classmethod
    def load(cls, dump_file: str, incident_config: IncidentConfig):
        config = get_config()
        with get_storage().open(dump_file, 'r') as f:
            content = yaml.load(f, Loader=yaml.CLoader)
        incident_ = cls(
            payload=content.get('payload'),
            status=content.get('status'),
            channel_id=content.get('channel_id'),
            config=incident_config,
            chain_steps=content.get('chain_steps', []),
            chain_enabled=content.get('chain_enabled', False),
            closed=content.get('closed', None),
            status_enabled=content.get('status_enabled', False),
            status_update_datetime=content.get('status_update_datetime'),
            updated=content.get('updated'),
            created=content.get('created'),
            assigned_user_id=content.get('assigned_user_id', ''),
            assigned_user=content.get('assigned_user', ''),
            assigned_fullname=content.get('assigned_fullname', ''),
            messenger_type=content.get('messenger_type', ''),
            uniq_id=content.get('uniq_id', ''),
            version=content.get('version', config.INCIDENT_ACTUAL_VERSION),
            frozen_until=content.get('frozen_until', None),
            frozen_until_source=content.get('frozen_until_source', None),
            chain_active_seconds=content.get('chain_active_seconds', 0.0),
            childs=content.get('childs', []),
            parents=content.get('parents', []),
            frozen_alerts=content.get('frozen_alerts', []),
        )
        incident_.ts = content.get('ts')
        incident_.link = incident_.generate_link(incident_config.application_url)
        incident_.task_link = content.get('task_link', '')
        incident_.history = content.get('history', [])
        return incident_

    def get_current_filename(self) -> str:
        """Get the current filename based on incident state"""
        env_config = get_environment_config()
        return f'{env_config.incidents_path}/{self.uniq_id}.yml'

    def serialize(self) -> dict:
        data = {
            f.name: getattr(self, f.name)
            for f in fields(self)
            if not f.metadata.get('runtime')
        }
        data.update({name: getattr(self, name) for name in self._COMPUTED_SERIALIZABLE})
        return dict(sorted(data.items()))

    def dump(self):
        path = self.get_current_filename()
        try:
            with get_storage().open(path, 'w') as f:
                yaml.dump(self.serialize(), f, NoAliasDumper, default_flow_style=False)
        except OSError as e:
            logger.error("Failed to write incident file", extra={'file': path, 'error': str(e)})
        try:
            if asyncio.get_event_loop().is_running():
                _ws_task = asyncio.create_task(incident_ws.update_row(self))
        except RuntimeError:
            pass

    def get_table_data(self, params) -> dict:
        alerts = self.payload.get('alerts', [])
        if len(alerts) > 1:
            group_labels = self.payload.get('groupLabels', {})
            common_labels = self.payload.get('commonLabels', {})
            common_annotations = self.payload.get('commonAnnotations', {})
        else:
            group_labels = {}
            common_labels = {}
            common_annotations = {}
        
        frozen_until = {alert['fingerprint']: normalize_param(alert['frozen_until']) for alert in self.frozen_alerts}
        shared_labels = {**common_labels, **group_labels}
        payload_fingerprints = {alert.get('fingerprint') for alert in alerts}
        display_status = 'frozen' if self.is_frozen else self.status
        hidden_values = {'_uniq_id': self.uniq_id, '_status': self.status}
        
        data = {
            **hidden_values,
            'uniq_id': self.uniq_id,
            'indicator': display_status,
            '_alerts_count': len(self.payload.get('alerts', [])),
            '_is_frozen': self.is_frozen,
            '_action_state': f"{self.is_frozen}|{self.status}|{self.assigned_user_id or ''}|{bool(self.task_link)}|{self.frozen_by_inhibition}|{self.frozen_by_maintenance}",
            '_assigned_user_id': self.assigned_user_id or '',
            '_assigned_fullname': self.assigned_fullname or '',
            '_responsive_data': {
                'group_labels': group_labels,
                'common_labels': filter_dict_keys(common_labels, group_labels),
                'common_annotations': common_annotations,
                'incident_info': {
                    'status': self.status,
                    'frozen_until': normalize_param(self.frozen_until) if self.frozen_until else None,
                    'frozen_by_inhibition': self.frozen_by_inhibition,
                    'frozen_by_maintenance': self.frozen_by_maintenance,
                    'created': normalize_param(self.created) if self.created else None,
                    'updated': normalize_param(self.updated) if self.updated else None,
                    'assigned_fullname': self.assigned_fullname if self.assigned_fullname else None,
                    'link': self.link,
                    'task_link': self.task_link,
                },
                'uniq_id': self.uniq_id,
                'can_freeze_alerts': self.status in self.ALERT_FREEZE_STATUSES,
                'alerts': [
                    {
                        'fingerprint': alert.get('fingerprint', ''),
                        'frozen_until': frozen_until.get(alert.get('fingerprint')),
                        'status': alert.get('status', ''),
                        'startsAt': alert.get('startsAt', ''),
                        'endsAt': alert.get('endsAt', ''),
                        'generatorURL': alert.get('generatorURL', ''),
                        'labels': filter_dict_keys(alert.get('labels', {}), common_labels),
                        'annotations': filter_dict_keys(alert.get('annotations', {}), common_annotations)
                    }
                    for alert in alerts
                ] + [
                    {
                        'fingerprint': frozen['fingerprint'],
                        'frozen_until': frozen_until[frozen['fingerprint']],
                        'status': '',
                        'startsAt': '',
                        'endsAt': '',
                        'generatorURL': '',
                        'labels': {
                            key: value for key, value in frozen.get('labels', {}).items()
                            if key not in shared_labels or shared_labels[key] != value
                        },
                        'annotations': {},
                    }
                    for frozen in self.frozen_alerts
                    if frozen['fingerprint'] not in payload_fingerprints
                ]
            }
        }
        data_object = {'incident': self, 'payload': self.payload}
        for key, value in params.items():
            if key in hidden_values:
                continue
            param = get_attr_by_key_chain(data_object, None, *value.split('.'))
            data[key] = normalize_param(param)
        return data

    def update_status(self, status: str) -> bool:
        now = datetime.now(UTC)
        self._schedule_status_change_by_timeout(status, now)
        status_changed = self._change_status(status, now)
        self.dump()
        return status_changed

    def update_state(
        self, alert_state: dict, *, chains=None, chain_name=None, chain_active_seconds: float | None = None,
    ) -> tuple[bool, bool]:
        new_status = self.effective_status(alert_state)
        now = datetime.now(UTC)
        self._schedule_status_change_by_timeout(alert_state['status'], now)
        if new_status == 'resolved' and self.status != 'resolved':
            if self.frozen_alerts:
                self._pause_alert_chain(chain_active_seconds)
            else:
                self.accumulate_chain_time(self.updated)
        state_updated = self.payload != alert_state
        if state_updated:
            self.payload = alert_state
        self._prepare_refiring_chain(new_status, chains, chain_name)
        status_updated = self._change_status(new_status, now)
        self.dump()
        return status_updated, state_updated

    def _alert_freeze_keeps_chain_paused(self) -> bool:
        return self.status == 'resolved' and (bool(self.frozen_alerts) or self.payload.get('status') == 'firing')

    def _pause_alert_chain(self, chain_active_seconds: float | None):
        if self.chain_is_active:
            if chain_active_seconds is None:
                self.accumulate_chain_time(self.updated)
            else:
                self.chain_active_seconds = chain_active_seconds

    def _prepare_refiring_chain(self, new_status: str, chains, chain_name):
        if new_status == 'firing' and self.needs_chain_on_refire:
            self.generate_chain(chains, chain_name, persist=False)

    def _change_status(self, status: str, now: datetime) -> bool:
        if self.status == status:
            return False
        self._set_status(status)
        self.updated = now
        return True

    def is_new_firing_alerts_added(self, alert_state: dict) -> bool:
        old_alerts_labels = self._get_firing_alerts_labels(self.payload)
        new_alerts_labels = self._get_firing_alerts_labels(alert_state)
        return any(label not in old_alerts_labels for label in new_alerts_labels)

    def is_some_firing_alerts_removed(self, alert_state: dict) -> bool:
        old_alerts_labels = self._get_firing_alerts_labels(self.payload)
        new_alerts_labels = self._get_firing_alerts_labels(alert_state)
        return any(label not in new_alerts_labels for label in old_alerts_labels)

    @staticmethod
    def gen_uuid(group_labels: dict | None) -> str:
        return str(uuid.uuid5(uuid.NAMESPACE_OID, json.dumps(group_labels)))

    @staticmethod
    def gen_uniq_id(group_labels: dict, datetime_: datetime) -> str:
        return str(uuid.uuid5(
            uuid.NAMESPACE_OID,
            json.dumps({'group_labels': group_labels, 'datetime': datetime_.isoformat()})
        ))

    ### PRIVATE METHODS ###

    def _set_status(self, status: str):
        was_running = self.chain_running
        self.status = status
        if status != 'deleted':
            self.record_event('status', status)
        if self.chain_running != was_running:
            self.record_event('chain', 'stop' if was_running else 'start')
        logger.debug("Status updated", extra={'uniq_id': self.uniq_id, 'status': status})
        if status == 'closed' and not self.closed:
            self.closed = datetime.now(UTC)

    def _schedule_status_change_by_timeout(self, status, now):
        if status != 'deleted':
            config = get_config()
            timeout_value = config.incident.timeouts.get(status)
            self.status_update_datetime = now + unix_sleep_to_timedelta(timeout_value)

    def _unchain(self, chains, steps):
        extended_steps = []
        for step in steps:
            if not matches_step(step, self.payload.get('commonLabels') or {}):
                continue
            if self._step_has_chain(step):
                _, value = self._get_step_type_and_value(step)
                nested_chain = chains.get(value)
                if nested_chain is None:
                    logger.warning("Chain not found", extra={'chain': value})
                    continue
                extended_steps.extend(self._unchain(chains, nested_chain.steps))
            else:
                extended_steps.append(step)
        return extended_steps

    @staticmethod
    def _get_step_type_and_value(step):
        return get_step_type_and_value(step)

    @staticmethod
    def _step_has_chain(step):
        """Check if step has a chain reference"""
        if hasattr(step, 'has_chain'):
            return step.has_chain()
        elif isinstance(step, dict):
            return step.get('chain') is not None
        return False

    @staticmethod
    def _get_firing_alerts_labels(alert_state):
        return [a.get('labels') for a in alert_state['alerts'] if a['status'] == 'firing']


async def unfreeze_incident(incident: 'Incident', queue: 'AsyncQueue', user_id=None):
    await remove_freeze_source(incident, queue, source=FreezeSource.ALL, user_id=user_id)


async def remove_freeze_source(
    incident: 'Incident',
    queue: 'AsyncQueue',
    source: FreezeSource,
    parent: str | None = None,
    user_id=None,
):
    if not incident.is_frozen and source != FreezeSource.PARENT:
        logger.info(f'Incident {incident.uniq_id} is not frozen, skipping unfreeze')
        return

    incident_status = incident.status
    if source == FreezeSource.TIME:
        incident.clear_time_freeze()
    elif source == FreezeSource.PARENT:
        if parent:
            incident.remove_freeze_parent(parent)
        else:
            incident.dump()
    elif source == FreezeSource.MAINTENANCE:
        if incident.frozen_until_source == FreezeSource.MAINTENANCE.value:
            incident.frozen_until = None
            incident.frozen_until_source = None
        if MAINTENANCE_PARENT_SENTINEL in incident.parents:
            incident.remove_freeze_parent(MAINTENANCE_PARENT_SENTINEL)
        else:
            incident._record_unfreeze()
            incident.dump()
    else:
        incident.unfreeze(user_id)

    await sync_after_freeze_change(incident, queue, incident_status)


async def sync_after_freeze_change(
    incident: 'Incident',
    queue: 'AsyncQueue',
    incident_status: str | None = None,
):
    if incident.is_frozen:
        await queue.delete_by_id(incident.uniq_id, delete_steps=True, delete_status=False)
        return

    incident_status = incident_status or incident.status
    await queue.put_first(datetime.now(UTC), QueueItemType.STATUS_CHECK, incident.uniq_id)
    await queue.recreate(incident.status, incident.uniq_id, incident.get_chain(), incident.chain_active_seconds)
    if incident_status != 'deleted':
        await queue.put(incident.status_update_datetime, QueueItemType.UPDATE_STATUS, incident.uniq_id)
