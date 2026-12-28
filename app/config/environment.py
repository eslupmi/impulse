import os
import re
from typing import Literal, cast, overload

from dotenv import load_dotenv
from pydantic import AnyHttpUrl, BaseModel, Field, ValidationError, field_validator, model_validator

load_dotenv()


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@overload
def _env_number[Number: (int, float)](name: str, parse: type[Number], default: Number) -> Number: ...


@overload
def _env_number[Number: (int, float)](name: str, parse: type[Number], default: None = None) -> Number | None: ...


def _env_number[Number: (int, float)](
    name: str, parse: type[Number], default: Number | None = None,
) -> Number | None:
    value = os.getenv(name)
    if value is None or (default is None and not value.strip()):
        return default
    try:
        return parse(value)
    except ValueError:
        raise ValidationError.from_exception_data(
            'EnvironmentConfig', [{'type': f'{parse.__name__}_parsing', 'loc': (name,), 'input': None}],
        ) from None


def _env_optional_str(name: str) -> str | None:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return None
    return value.strip()


class EnvironmentConfig(BaseModel):
    """Environment-based configuration loaded from environment variables"""
    
    messenger_address: str | None = Field(default_factory=lambda: _env_optional_str('MESSENGER_ADDRESS'), validate_default=True)
    impulse_address: str | None = Field(default_factory=lambda: _env_optional_str('IMPULSE_ADDRESS'), validate_default=True)

    # Authentication tokens and secrets
    auth_client_id: str = Field(
        default_factory=lambda: os.getenv('AUTH_CLIENT_ID', ''),
        description="OAuth client id for messenger auth"
    )
    auth_client_secret: str = Field(
        default_factory=lambda: os.getenv('AUTH_CLIENT_SECRET', ''),
        description="OAuth client secret for messenger auth"
    )
    auth_redirect_url: str = Field(
        default_factory=lambda: os.getenv('AUTH_REDIRECT_URL', ''),
        description="Full redirect URL for OAuth callback (e.g., 'https://domain.com/auth/callback')"
    )
    auth_cookie_secure: bool = Field(
        default_factory=lambda: _env_bool('AUTH_COOKIE_SECURE', True),
        description="Set auth cookie with Secure attribute"
    )
    
    # Jira integration (Cloud with Basic Auth)
    jira_base_url: str = Field(
        default_factory=lambda: os.getenv('JIRA_BASE_URL', ''),
        description="Jira base URL (e.g., 'https://your-domain.atlassian.net')"
    )
    jira_user_email: str = Field(
        default_factory=lambda: os.getenv('JIRA_USER_EMAIL', ''),
        description="Jira user email for Basic Auth"
    )
    jira_api_token: str = Field(
        default_factory=lambda: os.getenv('JIRA_API_TOKEN', ''),
        description="Jira API token for Basic Auth"
    )
    
    # Paths
    data_path: str = Field(
        default_factory=lambda: os.getenv('DATA_PATH', './data'),
        description="Path to data directory"
    )
    storage_backend: Literal['filesystem', 's3'] = Field(
        default_factory=lambda: cast(Literal['filesystem', 's3'], os.getenv('STORAGE_BACKEND', 'filesystem')),
        validate_default=True,
        description="Backend for persistent application state"
    )
    s3_bucket: str | None = Field(
        default_factory=lambda: _env_optional_str('STORAGE_S3_BUCKET_NAME'),
        description="Existing S3 bucket for application state"
    )
    s3_endpoint_url: str | None = Field(
        default_factory=lambda: _env_optional_str('STORAGE_S3_ENDPOINT_URL'),
        description="S3 endpoint URL"
    )
    s3_region: str | None = Field(
        default_factory=lambda: _env_optional_str('STORAGE_S3_REGION'),
        description="Optional S3 client region override"
    )
    s3_access_key_id: str | None = Field(
        default_factory=lambda: _env_optional_str('STORAGE_S3_ACCESS_KEY_ID'),
        repr=False,
        description="Optional S3 client access key override"
    )
    s3_secret_access_key: str | None = Field(
        default_factory=lambda: _env_optional_str('STORAGE_S3_SECRET_ACCESS_KEY'),
        repr=False,
        description="Optional S3 client secret key override"
    )
    config_path: str = Field(
        default_factory=lambda: os.getenv('CONFIG_PATH', './'),
        description="Path to configuration directory"
    )
    
    # Provider settings (for Google Calendar integration)
    provider_sync_interval: int = Field(
        default_factory=lambda: _env_number('CHAIN_PROVIDER_SYNC_INTERVAL_SECONDS', int, 60),
        description="Provider sync interval in seconds"
    )
    provider_max_events: int = Field(
        default_factory=lambda: _env_number('CHAIN_PROVIDER_MAX_EVENTS', int, 10),
        description="Maximum events to sync from provider"
    )
    provider_days_to_sync: int = Field(
        default_factory=lambda: _env_number('CHAIN_PROVIDER_DAYS_TO_SYNC', int, 7),
        description="Number of days to sync from provider"
    )
    provider_service_account_file: str = Field(
        default_factory=lambda: os.getenv('GOOGLE_SERVICE_ACCOUNT_FILE', './key.json'),
        description="Path to Google service account file"
    )
    
    # Logging
    log_level: str = Field(
        default_factory=lambda: os.getenv('LOG_LEVEL', 'INFO'),
        description="Logging level"
    )
    
    # HTTP prefix configuration
    http_prefix: str = Field(
        default_factory=lambda: os.getenv('HTTP_PREFIX', ''),
        description="HTTP prefix for reverse proxy deployments (e.g., '/impulse')"
    )
    
    # Server configuration
    listen_host: str = Field(
        default_factory=lambda: os.getenv('LISTEN_HOST', '0.0.0.0'),
        description="Host to listen on"
    )
    listen_port: int = Field(
        default_factory=lambda: _env_number('LISTEN_PORT', int, 5000),
        description="Port to listen on"
    )
    dev_messenger_rate_limit: int | None = Field(
        default_factory=lambda: _env_number('DEV_MESSENGER_RATE_LIMIT', int),
        description="Override messenger HTTP request limit (0 disables limiting)"
    )
    dev_messenger_rate_window: float | None = Field(
        default_factory=lambda: _env_number('DEV_MESSENGER_RATE_WINDOW', float),
        description="Override messenger HTTP rate-limit window in seconds"
    )
    dev_messenger_custom_address: str | None = Field(
        default_factory=lambda: _env_optional_str('DEV_MESSENGER_CUSTOM_ADDRESS'),
        description="Override Slack/Telegram API base URL"
    )
    dev_custom_freeze_time: str | None = Field(
        default_factory=lambda: _env_optional_str('DEV_CUSTOM_FREEZE_TIME'),
        description="Override manual freeze duration on button press (e.g. '5m', '10m')"
    )
    dev_edition: Literal['community', 'enterprise'] = Field(
        default_factory=lambda: cast(Literal['community', 'enterprise'], os.getenv('DEV_EDITION', 'community')),
        validate_default=True,
        description="Application edition; changing it requires a restart"
    )

    @field_validator('messenger_address', 'impulse_address')
    @classmethod
    def validate_base_url(cls, value):
        if value:
            url = AnyHttpUrl(value)
            if url.query or url.fragment or url.username or url.password:
                raise ValueError('Expected a base HTTP(S) URL without credentials, query or fragment')
            return value.rstrip('/')
        return None

    @model_validator(mode='after')
    def validate_storage(self):
        if self.storage_backend == 's3':
            for name, value in (('STORAGE_S3_BUCKET_NAME', self.s3_bucket),
                                ('STORAGE_S3_ENDPOINT_URL', self.s3_endpoint_url)):
                if not (value and value.strip()):
                    raise ValueError(f'{name} is required when STORAGE_BACKEND=s3')
        return self

    @field_validator('provider_sync_interval', 'provider_max_events', 'provider_days_to_sync', 'listen_port')
    @classmethod
    def validate_positive_integers(cls, v):
        """Validate that numeric settings are positive integers"""
        if v <= 0:
            raise ValueError("Configuration values must be positive integers")
        return v
    
    @field_validator('log_level')
    @classmethod
    def validate_log_level(cls, v):
        """Validate log level is valid"""
        valid_levels = ['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL']
        if v.upper() not in valid_levels:
            raise ValueError(f"Log level must be one of: {', '.join(valid_levels)}")
        return v.upper()
    
    @field_validator('dev_messenger_rate_limit')
    @classmethod
    def validate_dev_messenger_rate_limit(cls, v):
        if v is not None and v < 0:
            raise ValueError("DEV_MESSENGER_RATE_LIMIT must be >= 0")
        return v

    @field_validator('dev_messenger_rate_window')
    @classmethod
    def validate_dev_messenger_rate_window(cls, v):
        if v is not None and v <= 0:
            raise ValueError("DEV_MESSENGER_RATE_WINDOW must be positive")
        return v

    @field_validator('dev_messenger_custom_address')
    @classmethod
    def normalize_dev_messenger_custom_address(cls, v):
        return v.rstrip("/") if v else v

    @field_validator('dev_custom_freeze_time')
    @classmethod
    def validate_dev_custom_freeze_time(cls, v):
        if v is not None and not re.match(r'^\d+[smhd]$', v):
            raise ValueError("DEV_CUSTOM_FREEZE_TIME must be in format like '5m', '1h', '30s', or '2d'")
        return v

    @field_validator('http_prefix')
    @classmethod
    def validate_http_prefix(cls, v):
        """Validate HTTP prefix format"""
        if v and not v.startswith('/'):
            raise ValueError("HTTP prefix must start with '/' (e.g., '/impulse')")
        if v and v.endswith('/'):
            raise ValueError("HTTP prefix must not end with '/' (e.g., '/impulse' not '/impulse/')")
        return v

    @field_validator('jira_base_url')
    @classmethod
    def normalize_jira_base_url(cls, v):
        return v.rstrip("/") if v else v

    @property
    def storage_root(self) -> str:
        """Root for persistent state paths in the selected backend."""
        return '' if self.storage_backend == 's3' else self.data_path

    @property
    def incidents_path(self) -> str:
        """Computed property for incidents path"""
        return os.path.join(self.storage_root, "incidents")
    
    @property
    def config_file_path(self) -> str:
        """Computed property for config file path"""
        return os.path.join(self.config_path, "impulse.yml")
    
    @property
    def task_management_enabled(self) -> bool:
        """Check if Task management integration is enabled (all required fields are set)"""
        return all([
            self.jira_base_url,
            self.jira_user_email,
            self.jira_api_token
        ])


# Global instance - created once and reused
_env_config: EnvironmentConfig | None = None


def get_environment_config() -> EnvironmentConfig:
    """Get the singleton instance of environment configuration"""
    global _env_config
    if _env_config is None:
        _env_config = EnvironmentConfig()
    return _env_config
