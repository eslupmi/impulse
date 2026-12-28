import asyncio
from collections.abc import Mapping
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote

from fastapi.responses import Response
from jinja2 import Template, TemplateError

from app.config.config import get_config
from app.config.environment import get_environment_config
from app.http_client.errors import MESSENGER_TRANSPORT_ERRORS
from app.http_client.rate_limited_client import RateLimitedClient
from app.im.chain.chain_factory import ChainFactory
from app.im.groups import Group
from app.im.interactions import apply_interaction, stop_chain
from app.im.messenger_init import messenger_init_step_async, messenger_init_step_sync
from app.im.registry import TEAM_LINKS, get_provider_registry
from app.im.template import (
    assignment_template_context,
    chain_step_group,
    chain_step_user,
    chain_step_user_group,
    chain_template_context,
    freeze_template_context,
    incident_notifications_assignment,
    incident_notifications_freeze,
    incident_notifications_status_update,
    incident_notifications_unfreeze,
    status_update_template_context,
)
from app.im.user_groups import UserGroup
from app.im.user_store import UserUpdateScheduler, get_user_store
from app.im.users import ProfileUser, UserManager
from app.incident.freeze import FreezeSource
from app.incident.incident import unfreeze_incident
from app.integrations.jira_integration import JiraIntegration
from app.jinja_template import JinjaTemplate
from app.logging import logger
from app.logging_context import redact_messenger_url
from app.queue.constants import QueueItemType
from app.time import (
    calculate_freeze_time,
    format_freeze_expiration,
    unix_sleep_to_timedelta,
)
from messenger_api import (
    BaseApplicationConfig,
    IncidentPresentation,
    InteractionRequest,
    InteractiveProvider,
    MessageRef,
    MessengerProvider,
    NotificationContent,
    ProviderContext,
    ProviderIdentity,
    ProviderResponse,
    UserProfile,
)

if TYPE_CHECKING:
    from app.incident.incident import Incident
    from app.queue.queue import AsyncQueue

log_button_pressed = 'Button pressed'


class Application:
    jira: JiraIntegration | None = None
    task_management_integration: JiraIntegration | None = None

    def __init__(self, app_config: BaseApplicationConfig, channels, default_channel, webhooks=None,
                 *, provider: MessengerProvider):
        self.provider = provider
        self.provider_secrets: Mapping[str, str]
        self.http: RateLimitedClient | None = None
        self.type = app_config.type
        self.url = provider.url.rstrip('/')
        self.public_url = None
        self.team = provider.team
        self._app_config = app_config
        self.chains = ChainFactory.generate(
            app_config.chains,
            users=app_config.users or {},
            user_groups=app_config.user_groups or {},
            groups=app_config.groups or {},
            webhooks=webhooks or {},
        )
        self.templates = app_config.template_files
        self.body_template, self.header_template, self.status_icons_template = self.generate_template()

        self.channels = channels
        self.default_channel_id = self.channels[default_channel]['id']
        self.users = UserManager()
        self.user_groups = {name: UserGroup(name, group.users) for name, group in app_config.user_groups.items()}
        self.groups: dict = {}
        self.webhooks = webhooks or {}
        self._users_config = app_config.users if provider.descriptor.messaging_enabled else {}
        self._names_by_id = {str(info.id): name for name, info in self._users_config.items()}

        self._async_tasks: set = set()
        self._group_task: asyncio.Task | None = None
        
        self._user_scheduler: UserUpdateScheduler | None = None

    async def buttons_handler(self, payload, incidents, queue_):
        if not self.provider.descriptor.messaging_enabled:
            return Response(b'{}', status_code=200, media_type='application/json')
        if not isinstance(payload, InteractionRequest):
            raise TypeError('Provider callbacks require an InteractionRequest')
        provider = self.provider
        if not isinstance(provider, InteractiveProvider):
            raise TypeError(f'{provider.descriptor.provider_id} does not accept callbacks')
        result = await provider.parse_interaction(payload)
        if not isinstance(result, ProviderResponse):
            result = await apply_interaction(self, result, incidents, queue_)
        return Response(result.body, status_code=result.status_code, media_type=result.media_type)

    async def close(self):
        self.stop_sync()
        if self.http:
            await self.http.close()
        if self.jira:
            await self.jira.jira_client.close()

    def configure_scheduler(self, scheduler: UserUpdateScheduler) -> None:
        self._user_scheduler = scheduler
        if self.provider.descriptor.messaging_enabled:
            scheduler.schedule_missing(self._names_by_id)
        for chain in self.chains.values():
            if hasattr(chain, 'start_sync'):
                chain.start_sync()

    async def create_incident_message(self, incident, body, header, status_icons):
        message = self._presentation(incident, body, header, status_icons)
        result = await self.provider.create_incident(message)
        return result.thread_id if result else None

    def create_user(self, name, user_details):
        profile = UserProfile(
            id=user_details.get('id'), exists=bool(user_details.get('exists', False)),
            full_name=user_details.get('full_name'), username=user_details.get('username'),
            email=user_details.get('email'), timezone=user_details.get('timezone'),
        )
        notification_id = self.provider.mention_id(profile) if isinstance(self.provider, InteractiveProvider) else profile.id
        return ProfileUser(name=name, id_=user_details.get('id'), exists=user_details.get('exists', False),
                           full_name=user_details.get('full_name'), username=user_details.get('username'),
                           email=user_details.get('email'), timezone_=user_details.get('timezone'),
                           notification_id=notification_id,
                           serializer=getattr(self.provider, 'serialize_user', None))

    async def fetch_and_assign_user_name(self, incident, user_id, dump=True, ui_user=None) -> bool:
        users = self.users
        if users is None:
            logger.warning('User assignment skipped: messenger users are not initialized', extra={'user_id': user_id})
            return False
        user = users.get_user_by_id(user_id)
        if not (user and user.exists):
            user = await self._assign_from_api(user_id)
        if user is None:
            return False
        if str(incident.assigned_user_id) != str(user_id):
            actor = ui_user.get('id') if ui_user is not None else user_id
            incident.record_event('assign', user_id, user=actor)
        incident.assigned_user_id = user_id
        incident.assigned_user = user.username
        incident.assigned_fullname = user.full_name or '(empty)'
        logger.debug(f'Incident {incident.uniq_id} assigned', extra={'user_id': user_id})
        if dump:
            incident.dump()
        return True

    async def _assign_from_api(self, user_id):
        try:
            user_details = await self.get_user_details(user_id)
        except MESSENGER_TRANSPORT_ERRORS as error:
            logger.error('Failed to fetch user for assignment', extra={'user_id': user_id, 'error': str(error)})
            return None
        if not user_details['exists']:
            logger.warning('User not found, assignment skipped', extra={'user_id': user_id})
            return None
        return self._add_discovered_user(user_id, user_details)

    def form_body_header_status_icons(self, incident):
        body = self.body_template.form_message(incident.payload, incident)
        header = self.header_template.form_message(incident.payload, incident)
        status_icons = self.status_icons_template.form_message(incident.payload, incident)
        return body, header, status_icons

    def notification_template(self, source):
        return JinjaTemplate(source, autoescape=self.provider.descriptor.html_autoescape)

    def notification_header(self, incident):
        if not self.provider.descriptor.notification_headers:
            return None
        return self.header_template.form_message(incident.payload, incident)

    def generate_template(self):
        if not self.provider.descriptor.messaging_enabled:
            return JinjaTemplate(''), JinjaTemplate(''), JinjaTemplate('')
        provider = self.provider
        if not isinstance(provider, InteractiveProvider):
            raise TypeError(f'{provider.descriptor.provider_id} does not provide templates')

        def read_template(file_key):
            file_path = self.templates.get(file_key) if self.templates else None
            if file_path:
                with open(file_path) as source:
                    text = source.read()
                    Template(text)  # Reject malformed local overrides before publication.
                    return self.notification_template(text)
            try:
                source = Path('templates', f'{self.type}_{file_key}.j2').read_text(encoding='utf-8')
            except FileNotFoundError:
                source = provider.template_source(file_key)
            return self.notification_template(source)

        body_template = read_template('body')
        header_template = read_template('header')
        status_icons_template = read_template('status_icons')

        return body_template, header_template, status_icons_template

    def get_config_name_by_user_id(self, user_id: int | str) -> str | None:
        return self._names_by_id.get(str(user_id))

    def get_notification_destinations(self):
        if not self.provider.descriptor.messaging_enabled:
            return []
        return [a.get_notification_identifier() for a in self.admin_users]

    async def get_user_details(self, user_id: str | int):
        assert isinstance(user_id, (str, int))
        return asdict(await self.provider.fetch_user(user_id))

    async def handle_task_button(self, incident, queue_, user_id=None):
        if not self.task_management_integration:
            logger.error("Task management integration not initialized")
            return {"success": False, "message": "Task management integration not available"}

        return await self.task_management_integration.handle_button_press(incident, queue_, user_id)

    async def handle_ui_assignment(self, incident, user_id, queue, ui_user=None):
        str_user_id = str(user_id)
        if str(incident.assigned_user_id) == str_user_id:
            return False

        if not await self.fetch_and_assign_user_name(incident, str_user_id, dump=False, ui_user=ui_user):
            return False
        await queue.delete_by_id(incident.uniq_id, delete_steps=True, delete_status=False)
        self.track_async_task(asyncio.create_task(self.post_assignment_notification(incident, ui_user=ui_user)))
        stop_chain(incident, (ui_user or {}).get('id'))
        incident.dump()
        await self.update_incident_message(incident)
        return True

    async def handle_ui_unassign(self, incident, ui_user=None):
        if incident.status != 'resolved' or not incident.assigned_user_id:
            return False

        await self.handle_ui_release(incident, ui_user=ui_user)
        return True

    async def handle_ui_freeze(self, incident, freeze_option, user_id, queue, user_timezone=None, ui_user=None):
        if not await self._handle_freeze_action(
            incident, freeze_option, user_id, queue, user_timezone=user_timezone, ui_user=ui_user,
        ):
            return False
        await self.update_incident_message(incident)
        return True

    async def handle_ui_unfreeze(self, incident, queue, user_id=None):
        await self._handle_unfreeze_action(incident, user_id, queue)

    async def handle_ui_release(self, incident, ui_user=None):
        incident.release((ui_user or {}).get('id'))
        self.track_async_task(asyncio.create_task(self.post_unassignment_notification(incident, ui_user=ui_user)))
        await self.update_incident_message(incident)

    async def initialize_async(self):
        if not self.provider.descriptor.messaging_enabled:
            self.public_url = ''
            return
        redact_url = getattr(self.provider, 'redact_url', redact_messenger_url)
        logger.info(
            'Initializing messenger',
            extra={'messenger': self.type, 'url': redact_url(self.url)},
        )

        self.http = self._init_http_client()
        self.public_url = await self._init_public_url()
        self.users, stored = self._init_users()
        self.groups = await self._generate_groups(self.provider)
        if self.groups:
            logger.debug(f'Initialized {len(self.groups)} groups: {", ".join(self.groups.keys())}')

        await self.provider.activate()
        logger.info('Messenger initialized', extra={'messenger': self.type})
        return stored

    @messenger_init_step_sync('http_client')
    def _init_http_client(self) -> RateLimitedClient:
        return self._setup_http()

    @messenger_init_step_async('public_url')
    async def _init_public_url(self):
        address = self._app_config.impulse_address
        callback_url = f'{address}/app' if address else None
        assert self.http is not None
        identity = await self.provider.initialize(ProviderContext(self.http, callback_url))
        self.team = identity.team
        url = identity.public_url
        return url.rstrip("/") if url else url

    @messenger_init_step_sync('users')
    def _init_users(self):
        users = UserManager()
        stored = get_user_store().get_all_users_by_type(self.type)
        for user_id, data in stored.items():
            users.add_user(user_id, self.create_user(user_id, dict(data, id=user_id, exists=True)))
        return users.rebind(self._users_config, self._app_config.admin_users, self.create_user), stored

    def _apply_admin_role(self, user, config_name):
        user.roles = ['admin'] if config_name in self._app_config.admin_users else []

    @property
    def admin_users(self):
        return [self.users.get(name) for name in self._app_config.admin_users]

    def reuse_runtime(self, previous):
        """Bind new declarations to the live connection without activating callbacks again."""
        self.http = previous.http
        self.public_url = previous.public_url
        self._async_tasks = previous._async_tasks
        self.provider = previous.provider
        if not self.provider.descriptor.messaging_enabled:
            return
        self.users = previous.users.rebind(self._users_config, self._app_config.admin_users, self.create_user)
        known = {group.id: group.name for group in previous.groups.values() if group.exists}
        self.groups = self._bind_groups(known)

    def start_sync(self, previous, groups_provider):
        previous.stop_sync(self)
        self.configure_scheduler(previous._user_scheduler)
        if self.groups:
            self._group_task = asyncio.create_task(self.refresh_groups(groups_provider))
            self.track_async_task(self._group_task)

    def stop_sync(self, successor=None):
        if self._group_task:
            self._group_task.cancel()
        for name, chain in self.chains.items():
            if not hasattr(chain, 'cleanup'):
                continue
            replacement = successor.chains.get(name) if successor else None
            if replacement and getattr(replacement, 'calendar_id', None) == chain.calendar_id:
                chain.reconfigure(replacement)
                successor.chains[name] = chain
            else:
                chain.cleanup()

    async def refresh_groups(self, provider):
        try:
            address = self._app_config.impulse_address
            await provider.initialize(ProviderContext(self.http, f'{address}/app' if address else None))
            self.groups = await self._generate_groups(provider)
        except Exception as error:  # noqa: BLE001
            logger.warning("Failed to refresh groups", extra={'error_type': type(error).__name__})

    async def notify(self, incident, step):
        if not self.provider.descriptor.messaging_enabled:
            return 200
        messenger = self.type
        notify_type = step['name']
        if notify_type == 'user':
            text_template = self.notification_template(chain_step_user[messenger])
        elif notify_type == 'user_group':
            text_template = self.notification_template(chain_step_user_group[messenger])
        elif notify_type == 'group':
            text_template = self.notification_template(chain_step_group[messenger])
        else:
            text_template = self.notification_template(chain_step_user_group[messenger])
        text = text_template.form_notification(**chain_template_context(self, incident, step))
        header = self.notification_header(incident)
        response_code = await self._post_notification(incident, header, text)
        logger.info(f'Chain step {notify_type} \'{step["value"]}\'', extra={'uniq_id': incident.uniq_id})
        return response_code

    async def post_assignment_notification(self, incident, ui_user=None):
        config = get_config()
        if not config.incident.notifications.assignment or not incident.assigned_user_id:
            return

        try:
            header = self.notification_header(incident)
            text = self.notification_template(incident_notifications_assignment[self.type]).form_notification(
                **assignment_template_context(self, incident, ui_user)
            )
            await self._post_notification(incident, header, text)
            logger.debug(f'Posted assignment notification for incident {incident.uniq_id}')

        except MESSENGER_TRANSPORT_ERRORS + (TemplateError, KeyError) as e:
            logger.error(f'Failed to post assignment notification for incident {incident.uniq_id}: {e}')

    async def _post_notification(self, incident, header, text):
        result = await self.provider.post_notification(
            MessageRef(incident.channel_id, incident.ts), NotificationContent(text=text, header=header),
        )
        return result.status_code

    async def post_unassignment_notification(self, incident_obj, ui_user=None):
        config = get_config()
        if not config.incident.notifications.assignment:
            return

        try:
            header = self.notification_header(incident_obj)
            text = self.notification_template(incident_notifications_assignment[self.type]).form_notification(
                **assignment_template_context(self, incident_obj, ui_user)
            )
            await self._post_notification(incident_obj, header, text)
            logger.debug(f'Posted unassignment notification for incident {incident_obj.uniq_id}')

        except MESSENGER_TRANSPORT_ERRORS + (TemplateError, KeyError) as e:
            logger.error(f'Failed to post unassignment notification for incident {incident_obj.uniq_id}: {e}')

    async def post_freeze_notification(self, incident_: 'Incident', ui_user=None):
        if not self.provider.descriptor.messaging_enabled:
            return
        config = get_config()
        if not config.incident.notifications.freeze:
            return

        text = self.notification_template(incident_notifications_freeze[self.type]).form_notification(
            **freeze_template_context(incident_, ui_user)
        )
        header = self.notification_header(incident_)
        await self._post_notification(incident_, header, text)

    async def post_unfreeze_notification(self, incident_: 'Incident', ui_user=None):
        if not self.provider.descriptor.messaging_enabled:
            return
        config = get_config()
        if not config.incident.notifications.unfreeze:
            return
        text = self.notification_template(incident_notifications_unfreeze[self.type]).form_notification(
            **freeze_template_context(incident_, ui_user)
        )

        header = self.notification_header(incident_)
        await self._post_notification(incident_, header, text)

    def track_async_task(self, task):
        self._async_tasks.add(task)
        task.add_done_callback(self._async_tasks.discard)

    async def update(self, incident, incident_status, alert_state, updated_status, previous_payload=None) -> bool:
        if incident.is_frozen or not await self.update_incident_message(incident):
            return False

        if updated_status and incident_status != 'closed' and get_config().incident.notifications.status_update:
            text_template = self.notification_template(incident_notifications_status_update[self.type])
            text = text_template.form_notification(
                **status_update_template_context(self, incident, alert_state, previous_payload)
            )

            header = self.notification_header(incident)
            await self._post_notification(incident, header, text)
        return True

    async def update_incident_message(self, incident) -> bool:
        if not self.provider.descriptor.messaging_enabled:
            return False
        body, header, status_icons = self.form_body_header_status_icons(incident)
        tz_str = self._get_user_timezone_str(incident.assigned_user_id)
        message = self._presentation(incident, body, header, status_icons, tz_str)
        try:
            await self.provider.update_incident(message)
        except MESSENGER_TRANSPORT_ERRORS + (RuntimeError,) as error:
            logger.warning('Incident message update failed', extra={
                'uniq_id': incident.uniq_id, 'channel_id': incident.channel_id, 'messenger': self.type,
                'error': str(error) if isinstance(error, RuntimeError) else type(error).__name__,
            })
            return False
        return True

    @staticmethod
    def _presentation(incident, body, header, status_icons, tz_str=None):
        return IncidentPresentation(
            channel_id=incident.channel_id, thread_id=incident.ts, status=incident.status,
            header=header, body=body, status_icon=status_icons, chain_enabled=incident.chain_enabled,
            frozen=incident.is_frozen, frozen_by_inhibition=incident.frozen_by_inhibition,
            frozen_by_maintenance=incident.frozen_by_maintenance,
            frozen_until=incident.frozen_until.isoformat() if incident.frozen_until else None,
            can_unfreeze=incident.can_manual_unfreeze(), task_link=incident.task_link, timezone=tz_str,
            frozen_until_text=(format_freeze_expiration(incident.frozen_until, tz_str or get_config().app.general.timezone)
                               if incident.frozen_until else None),
            can_create_task=bool(get_config().app.task_management and get_environment_config().task_management_enabled),
        )

    ### PRIVATE METHODS ###

    def _add_discovered_user(self, user_id, user_details):
        user_id_str = str(user_id)
        existing_user = self.users.get_user_by_id(user_id)
        if existing_user and existing_user.exists:
            return existing_user

        get_user_store().save(user_id_str, self.type, user_details)
        config_name = self.get_config_name_by_user_id(user_id_str)
        user = self.create_user(self._format_display_name(user_details), user_details)
        self._apply_admin_role(user, config_name)
        self.users.add_user(user_id_str, user, config_name=config_name)
        if self._user_scheduler:
            self._user_scheduler.schedule_update(user_id_str)
        return user

    @staticmethod
    def _format_display_name(user_details: dict) -> str:
        full_name = user_details.get('full_name')
        if full_name:
            return full_name
        username = user_details.get('username')
        if username:
            return f"@{username}"
        return "(empty)"

    async def _generate_groups(self, provider):
        if not self._app_config.groups:
            return {}
        known = {group.id: group.name for group in self.groups.values() if group.exists}
        known.update({group.id: group.name for group in await provider.fetch_groups() if group.exists})
        return self._bind_groups(known)

    def _bind_groups(self, known):
        groups = {}
        for name, info in self._app_config.groups.items():
            group_id = info['id'] if isinstance(info, dict) else info.id
            groups[name] = Group(name, known.get(group_id), group_id, group_id in known)
        return groups

    def _get_user_timezone_str(self, user_id: str | None = None) -> str:
        if user_id and self.users:
            user_tz = self.users.get_user_timezone(user_id)
            if user_tz:
                return user_tz
        return get_config().app.general.timezone

    @staticmethod
    def get_incident_link(provider_id, channel_id, thread_id, public_url, team=None):
        try:
            registration = get_provider_registry().resolve(provider_id)
        except ValueError:
            return None
        if registration.incident_url:
            if provider_id in TEAM_LINKS:
                team = TEAM_LINKS[provider_id]['post_team']
            return registration.incident_url(MessageRef(channel_id, thread_id), ProviderIdentity(public_url, team))
        return None

    def get_user_profile_url(self, user_id: str, user: ProfileUser) -> str | None:
        if self.type in TEAM_LINKS:
            if not self.team or not user.username:
                return None
            return TEAM_LINKS[self.type]['user_url'].format(
                base=self.public_url, team=quote(self.team.lower(), safe=''), username=quote(user.username, safe=''),
            )
        profile = UserProfile(id=str(user_id), exists=user.exists, username=user.username)
        return self.provider.user_url(profile, ProviderIdentity(self.public_url, self.team))

    @staticmethod
    def resolve_freeze_time(freeze_option: str | datetime, user_timezone: str | None = None) -> datetime:
        """Turn a freeze option (tomorrow, next_monday, ...) or an explicit datetime into the freeze end."""
        if isinstance(freeze_option, datetime):
            return freeze_option
        if custom_freeze := get_environment_config().dev_custom_freeze_time:
            return datetime.now(UTC) + unix_sleep_to_timedelta(custom_freeze)
        general = get_config().app.general
        return calculate_freeze_time(freeze_option, general, user_timezone or general.timezone)

    async def apply_time_freeze(
            self, incident_: 'Incident', until: datetime, queue_: 'AsyncQueue', source: FreezeSource,
            user_id=None,
    ):
        """Core time-based freeze used by manual freeze, maintenance and other auto sources."""
        incident_.freeze(until, source, user_id)
        await queue_.delete_by_id(incident_.uniq_id, delete_steps=True, delete_status=False)
        await queue_.put(until, QueueItemType.UNFREEZE, incident_.uniq_id, data=source.value)

    async def _handle_freeze_action(
            self, incident_: 'Incident', freeze_option: str | datetime, user_id: str, queue_: 'AsyncQueue',
            user_timezone: str | None = None, ui_user=None,
    ):
        if not self.provider.descriptor.messaging_enabled:
            return False
        logger.info(log_button_pressed, extra={'uniq_id': incident_.uniq_id, 'button': 'freeze', 'user_id': user_id})

        freeze_time = self.resolve_freeze_time(freeze_option, user_timezone)
        if user_id and not await self.fetch_and_assign_user_name(incident_, user_id, dump=False):
            return False
        await self.apply_time_freeze(incident_, freeze_time, queue_, source=FreezeSource.TIME, user_id=user_id)
        await self.post_freeze_notification(incident_, ui_user=ui_user)
        return True

    def _handle_task_action(self, incident_, user_id, queue_):
        logger.info(log_button_pressed, extra={'uniq_id': incident_.uniq_id, 'button': 'task', 'user_id': user_id})
        self.track_async_task(asyncio.create_task(self.handle_task_button(incident_, queue_, user_id)))

    async def _handle_unfreeze_action(self, incident_: 'Incident', user_id: str | int | None, queue_: 'AsyncQueue'):
        if not incident_.can_manual_unfreeze():
            return
        logger.info(log_button_pressed, extra={'uniq_id': incident_.uniq_id, 'button': 'unfreeze', 'user_id': user_id})
        await queue_.delete_by_id_and_type(incident_.uniq_id, QueueItemType.UNFREEZE)
        await unfreeze_incident(incident_, queue_, user_id)
        await self.update_incident_message(incident_)

    def _setup_http(self) -> RateLimitedClient:
        env = get_environment_config()
        rate_limit = self.provider.descriptor.rate_limit
        rate_window = self.provider.descriptor.rate_window_seconds
        if env.dev_messenger_rate_limit is not None:
            rate_limit = env.dev_messenger_rate_limit if env.dev_messenger_rate_limit > 0 else None
        if env.dev_messenger_rate_window is not None:
            rate_window = env.dev_messenger_rate_window

        if rate_limit:
            logger.debug(
                f"Rate limit: "
                f"{rate_limit} requests per {rate_window}s", extra={'messenger': self.type}
            )
        else:
            logger.info(f"{self.type.capitalize()} rate limiting disabled")

        client = RateLimitedClient(
            rate_limit=rate_limit,
            rate_window=rate_window,
            retry_attempts=3,
            timeout=30.0,
            connector_limit=100,
            connector_limit_per_host=30,
            redact_url=getattr(self.provider, 'redact_url', redact_messenger_url),
        )
        client.initialize_client()
        return client
