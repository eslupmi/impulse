

import os
from collections.abc import Mapping
from types import MappingProxyType

from app.config.environment import get_environment_config
from app.config.validation import TaskManagementConfig
from app.im.application import Application
from app.im.registry import get_provider_registry
from app.integrations.jira_client import JiraClient
from app.integrations.jira_integration import JiraIntegration
from app.logging import logger
from messenger_api import BaseApplicationConfig


def get_application(app_config: BaseApplicationConfig, channels, default_channel,
                   task_management_config: TaskManagementConfig | None = None,
                   webhooks=None, previous: Application | None = None):
    registration = get_provider_registry().resolve(app_config.type)
    env = get_environment_config()
    secrets: Mapping[str, str]
    if previous is None:
        environment = dict(os.environ)
        if env.dev_messenger_custom_address:
            environment['DEV_MESSENGER_CUSTOM_ADDRESS'] = env.dev_messenger_custom_address
        secrets = MappingProxyType(environment)
    else:
        secrets = previous.provider_secrets
    provider = registration.factory(app_config, secrets)
    messenger = Application(app_config, channels, default_channel, webhooks=webhooks, provider=provider)
    messenger.provider_secrets = secrets
    if previous is not None:
        messenger.jira = previous.jira
    if task_management_config:
        if env.task_management_enabled:
            if messenger.jira is None:
                client = JiraClient(env.jira_base_url, env.jira_user_email, env.jira_api_token)
                messenger.jira = JiraIntegration(client, tm_type=task_management_config.type.value)
            messenger.task_management_integration = messenger.jira
        else:
            logger.warning("Task management is configured but ENVs are not set")
    return messenger
