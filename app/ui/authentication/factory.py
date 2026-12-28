from pathlib import Path
from typing import TYPE_CHECKING

from app.im.registry import get_provider_registry
from app.im.user_store import get_user_store
from app.logging import logger
from app.storage import get_storage
from app.ui.authentication.manager import UserAuthenticationManager
from app.ui.authentication.models.auth_user import AuthUser
from app.ui.authentication.providers.registered_provider import (
    RegisteredAuthenticationProvider,
)
from app.ui.authentication.providers.unsupported_provider import (
    UnsupportedAuthenticationProvider,
)
from app.ui.authentication.session_store import FileSessionStore

if TYPE_CHECKING:
    from app.config.environment import EnvironmentConfig
    from app.config.validation import ImpulseConfig

def configured_users(config: 'ImpulseConfig') -> dict[str, AuthUser]:
    if config.messenger.type == "none":
        return {}
    return {
        str(user.id): AuthUser(id=str(user.id), username=name, messenger=config.messenger.type)
        for name, user in config.messenger.users.items()
    }


def _build_provider(messenger_type: str, client_id: str, client_secret: str, redirect_uri: str,
                    config: 'ImpulseConfig'):
    registration = get_provider_registry().resolve(messenger_type)
    if registration.authentication_factory:
        if client_id and client_secret and redirect_uri:
            return RegisteredAuthenticationProvider(
                registration.authentication_factory(client_id, client_secret, config.messenger))
        logger.warning('Auth disabled: AUTH_CLIENT_ID, AUTH_CLIENT_SECRET and AUTH_REDIRECT_URL are required',
                       extra={'messenger': messenger_type})
    return UnsupportedAuthenticationProvider()


def build_auth_manager(config: 'ImpulseConfig', env_config: 'EnvironmentConfig', http_prefix: str = "") -> UserAuthenticationManager:
    messenger_type = config.messenger.type
    client_id = env_config.auth_client_id.strip()
    client_secret = env_config.auth_client_secret.strip()
    redirect_uri = env_config.auth_redirect_url.strip()
    users = configured_users(config)
    provider = _build_provider(messenger_type, client_id, client_secret, redirect_uri, config)
    default_redirect_path = http_prefix or "/"

    return UserAuthenticationManager(
        provider=provider,
        redirect_uri=redirect_uri,
        cookie_secure=env_config.auth_cookie_secure,
        cookie_path=http_prefix or "/",
        allowed_user_ids=set(users),
        default_redirect_path=default_redirect_path,
        allowed_redirect_prefixes={default_redirect_path},
        configured_users=users,
        session_store=FileSessionStore(
            root_dir=str(Path(env_config.storage_root) / "sessions"), storage=get_storage(env_config)
        ),
        user_store=get_user_store(),
    )
