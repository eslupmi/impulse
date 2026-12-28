from enum import Enum
from graphlib import TopologicalSorter
from typing import Any, Literal

from pydantic import BaseModel, Field, SerializeAsAny, field_serializer, field_validator, model_validator

from app.config.environment import get_environment_config
from app.im.chain.conditions import validate_step
from messenger_api import BaseApplicationConfig
from messenger_api.schema import ClockTime, CloudChain, Duration, ScheduleChain, Timezone


ADDRESS_ENV = {'address': 'MESSENGER_ADDRESS', 'impulse_address': 'IMPULSE_ADDRESS'}


class TaskManagementType(str, Enum):
    """Supported task management types"""
    JIRA = "jira"


class TaskManagementTemplateFiles(BaseModel):
    """Task management template files configuration"""
    summary: str | None = Field(None, description="Summary template path")
    description: str | None = Field(None, description="Description template path")

    def get(self, key: str, default: str | None = None) -> str | None:
        return getattr(self, key) or default


class TaskManagementConfig(BaseModel):
    """Task management configuration"""
    type: TaskManagementType = Field(..., description="Task management type")
    project_key: str = Field(..., description="Project key in the task management system")
    template_files: TaskManagementTemplateFiles | None = Field(
        TaskManagementTemplateFiles(summary=None, description=None),
        description="Template files for task creation"
    )


class GeneralConfig(BaseModel):
    """General configuration"""
    workday_start: ClockTime = Field("09:00", description="Time when workday starts")
    week_start: str = Field("Mon", description="First day of the week")
    timezone: Timezone = Field("UTC", description="Default timezone for freeze calculations")

    @field_validator('week_start')
    @classmethod
    def validate_week_start_format(cls, v):
        """Validate week_start format"""
        valid_days = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', '0', '1', '2', '3', '4', '5', '6', '7']
        if v not in valid_days:
            raise ValueError(f"week_start must be one of {valid_days}")
        return v


class IncidentTimeouts(BaseModel):
    """Incident timeout configuration"""
    firing: Duration = Field("6h", description="Firing timeout")
    unknown: Duration = Field("6h", description="Unknown timeout")
    resolved: Duration = Field("12h", description="Resolved timeout")
    closed: Duration = Field("90d", description="Closed timeout")

    def get(self, key: str) -> str | None:
        return getattr(self, key) or None


class IncidentNotifications(BaseModel):
    """Incident notification configuration"""
    assignment: bool | None = Field(True, description="Assigned notifications")
    new_firing: bool | None = Field(True, description="New firing notifications")
    partial_resolved: bool | None = Field(True, description="Partial resolved notifications")
    status_update: bool | None = Field(True, description="Status update notifications")
    freeze: bool | None = Field(False, description="Freeze notifications")
    unfreeze: bool | None = Field(True, description="Unfreeze notifications")

    def get(self, key: str) -> bool:
        return getattr(self, key) or False


class IncidentConfig(BaseModel):
    """Incident configuration"""
    notifications: IncidentNotifications = Field(default_factory=IncidentNotifications)
    timeouts: IncidentTimeouts = Field(default_factory=IncidentTimeouts, description="Incident timeouts")

    @field_validator('timeouts', 'notifications', mode='before')
    @classmethod
    def default_timeouts(cls, value):
        return {} if value is None else value


class RouteConfig(BaseModel):
    """Route configuration"""
    channel: str = Field(..., description="Default channel")
    chain: str | None = Field(None, description="Default chain")
    matchers: list[str] = Field([], description="Route matchers")
    routes: list['RouteConfig'] = Field([], description="Nested routes")


class UIColumn(BaseModel):
    """UI column configuration"""
    name: str = Field(..., description="Column name")
    header: str = Field(..., description="Column header")
    value: str = Field(..., description="Column value path")
    type: str | None = Field("string", description="Column type (string, datetime, link, etc.)")
    visible: bool | None = Field(True, description="Column visibility")
    url: str | None = Field(None, description="URL for link type")
    format: str | None = Field("relative", description="Datetime format (absolute, relative)")

    @model_validator(mode='after')
    def validate_link_type(self):
        """Validate link type requirements"""
        if self.type == "link" and not self.url:
            raise ValueError("'url' is required when type is 'link'")
        return self


class UISorting(BaseModel):
    """UI sorting configuration for a single column"""
    column_name: str = Field(..., description="Column name to sort by")
    sort_order: Literal["asc", "desc", "none"] = Field(..., description="Sort order")
    order: list[str] | None = Field(None,
                                       description="Custom order values for sorting (required when sort_order is 'none')")

    @model_validator(mode='after')
    def validate_custom_order(self):
        """Validate that order is provided when sort_order is 'none'"""
        if self.sort_order == "none" and not self.order:
            raise ValueError("'order' field is required when sort_order is 'none'")
        return self

    @classmethod
    def from_dict(cls, sort_dict: dict[str, str | list[str]]) -> "UISorting":
        """Create UISorting from dictionary format used in config"""
        column_keys = [k for k in sort_dict if k != 'order']
        if len(column_keys) != 1:
            raise ValueError("Each sorting rule must have exactly one column name as key")

        column_name = column_keys[0]
        sort_order = sort_dict[column_name]
        order = sort_dict.get('order')

        if sort_order not in ['asc', 'desc', 'none']:
            raise ValueError(f"Sort order must be 'asc', 'desc', or 'none', got: {sort_order}")

        return cls.model_validate(dict(column_name=column_name, sort_order=sort_order, order=order))


class UIConfig(BaseModel):
    """UI configuration"""
    columns: list[UIColumn] = Field(..., description="Column configurations")
    colors: dict[str, dict[str, str]] | None = Field({}, description="Color configurations")
    filters: list[str] | None = Field([], description="Default filters")
    sorting: list[UISorting] | None = Field([], description="Sort rules")

    @field_validator('sorting', mode='before')
    @classmethod
    def validate_sorting_format(cls, v):
        """Convert dictionary format to UISorting objects"""
        if v is None:
            return v

        if not isinstance(v, list):
            raise ValueError("Sorting must be a list of sort rules")

        sorting_objects = []
        for sort_rule in v:
            if isinstance(sort_rule, dict):
                sorting_objects.append(UISorting.from_dict(sort_rule))
            elif isinstance(sort_rule, UISorting):
                sorting_objects.append(sort_rule)
            else:
                raise ValueError("Each sorting rule must be a dictionary or UISorting object")

        return sorting_objects


class WebhookConfig(BaseModel):
    """Webhook configuration"""
    url: str = Field(..., description="Webhook URL")
    data: dict[str, Any] | None = Field({}, description="Webhook data")
    json_payload: dict[str, Any] | str | None = Field(None, alias="json", description="Webhook JSON payload")
    auth: str | None = Field(None, description="HTTP Basic Auth")

    @model_validator(mode='after')
    def validate_data_json_conflict(self):
        """Validate that data and json are mutually exclusive"""
        has_data = self.data and len(self.data) > 0
        has_json = self.json_payload is not None and (
            (isinstance(self.json_payload, dict) and len(self.json_payload) > 0) or 
            (isinstance(self.json_payload, str) and len(self.json_payload.strip()) > 0)
        )
        
        if has_data and has_json:
            raise ValueError("Cannot specify both 'data' and 'json' fields - use one or the other")
        
        return self


class InhibitRule(BaseModel):
    """Single inhibition rule configuration for AlertManager-style inhibition"""
    source_matchers: list[str] = Field(..., description="Source matchers (e.g., 'severity =~ \"critical\"')")
    target_matchers: list[str] = Field(..., description="Target matchers (e.g., 'severity =~ \"warning\"')")
    equal: list[str] = Field([], description="Labels that must be equal between source and target")


class ImpulseConfig(BaseModel):
    """Main Impulse configuration"""
    general: GeneralConfig = Field(default_factory=GeneralConfig, description="General configuration")
    messenger: SerializeAsAny[BaseApplicationConfig] = Field(..., description="Messenger configuration")
    incident: IncidentConfig = Field(default_factory=IncidentConfig, description="Incident configuration")
    route: RouteConfig | None = Field(None, description="Route configuration")
    ui: UIConfig | None = Field(None, description="UI configuration")
    webhooks: dict[str, WebhookConfig] = Field({}, description="Webhook configurations")
    task_management: TaskManagementConfig | None = Field(None, description="Task management configuration")
    inhibit_rules: list[InhibitRule] = Field([], description="Inhibition rules for AlertManager-style inhibition")

    @field_validator('incident', mode='before')
    @classmethod
    def default_incident(cls, value):
        return {} if value is None else value

    @field_validator('messenger', mode='before')
    @classmethod
    def validate_messenger(cls, value):
        from app.im.registry import CALLBACK_PROVIDERS, TEAM_LINKS, get_provider_registry

        if isinstance(value, BaseApplicationConfig):
            value = value.model_dump(exclude=set(ADDRESS_ENV), by_alias=True)
        if not isinstance(value, dict):
            raise ValueError('Messenger configuration must be a mapping')  # noqa: TRY004
        removed = [f"messenger.{key} -> {var}" for key, var in ADDRESS_ENV.items() if key in value]
        if removed:
            raise ValueError(f"Move addresses from YAML to the environment: {', '.join(removed)}")

        provider = value.get('type', '')
        model = get_provider_registry().resolve(provider).config_model
        env = get_environment_config()
        # Provider API v1 still expects the resolved addresses in its configuration.
        settings = dict(value, impulse_address=env.impulse_address)
        if 'address' in model.model_fields:
            if not env.messenger_address:
                raise ValueError(f"Set MESSENGER_ADDRESS in the environment for {provider}")
            settings['address'] = env.messenger_address
        if provider in CALLBACK_PROVIDERS and not env.impulse_address:
            raise ValueError(f"Set IMPULSE_ADDRESS in the environment for {provider}")
        if provider in TEAM_LINKS and settings.get('team') is None:
            settings['team'] = ''
        return model.model_validate(settings)

    @field_serializer('messenger', mode='wrap')
    def serialize_messenger(self, value, handler):
        settings = handler(value)
        for key in ADDRESS_ENV:
            settings.pop(key, None)
        return settings

    @model_validator(mode='after')
    def validate_references(self):
        from app.route.matcher import Matcher

        if self.ui:
            names = {column.name for column in self.ui.columns}
            referenced = {rule.column_name for rule in self.ui.sorting or []}
            missing = (referenced | set(self.ui.colors or {})) - names
            if missing:
                raise ValueError(f"Unknown UI columns: {', '.join(sorted(missing))}")
        for rule in self.inhibit_rules:
            for expression in rule.source_matchers + rule.target_matchers:
                Matcher(expression)

        messenger = self.messenger
        if messenger.type != 'none' and not self.route:
            raise ValueError(f"'route' field is required when type is {messenger.type}")
        routes = [self.route] if self.route else []
        while routes:
            route = routes.pop()
            if messenger.type != 'none' and route.channel not in messenger.channels:
                raise ValueError(f"Route channel '{route.channel}' not found in messenger channels")
            if route.chain is not None and route.chain not in messenger.chains:
                raise ValueError(f"Route chain '{route.chain}' not found in messenger chains")
            for expression in route.matchers:
                Matcher(expression)
            routes.extend(route.routes)

        if messenger.type != 'none':
            ids = [str(user.id) for user in messenger.users.values()]
            if len(ids) != len(set(ids)):
                raise ValueError("Each messenger user ID must have a single name")
            if any(not (group.get('id') if isinstance(group, dict) else getattr(group, 'id', None))
                   for group in messenger.groups.values()):
                raise ValueError("Expected provider group definitions with IDs")
        for user in messenger.admin_users:
            if user not in messenger.users:
                raise ValueError(f"Admin user '{user}' not found in users")
        for name, group in messenger.user_groups.items():
            for user in group.users:
                if user not in messenger.users:
                    raise ValueError(f"Unknown user '{user}' in user group '{name}'")

        targets = {'user': messenger.users, 'user_group': messenger.user_groups, 'group': messenger.groups,
                   'chain': messenger.chains, 'webhook': self.webhooks}
        graph = TopologicalSorter()
        for name, chain in messenger.chains.items():
            if isinstance(chain, ScheduleChain):
                steps = [step for entry in chain.schedule for step in entry.steps]
            elif isinstance(chain, CloudChain):
                steps = chain.default_steps
            elif isinstance(chain, list):
                steps = chain
            else:
                continue  # UI shifts live in storage
            for step in steps:
                validate_step(step)
                kind, value = step.get_type_and_value()
                if kind != 'wait' and value not in targets[kind]:
                    raise ValueError(f"Unknown {kind} '{value}' in chain '{name}'")
                if kind == 'chain':
                    if isinstance(messenger.chains[value], dict):
                        raise ValueError("UI chains can only be selected by a route")
                    graph.add(name, value)
        graph.prepare()  # reject cycles before expanding nested chains
        return self


def validate_config(config_dict: dict) -> ImpulseConfig:
    return ImpulseConfig.model_validate(config_dict)
