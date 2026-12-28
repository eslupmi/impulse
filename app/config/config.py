from app.config.environment import get_environment_config
from app.config.loader import load_and_validate_config
from app.config.validation import ImpulseConfig
from app.im.channel_manager import ChannelManager
from app.logging import logger

INCIDENT_SCHEMA_VERSION = 'v3.7.0'
MAINTENANCE_SCHEMA_VERSION = 'v3.8.0'


class UnifiedConfig:
    """
    Unified configuration for application settings.
    Uses ImpulseConfig as source of truth for application configuration.
    Environment configuration should be accessed via get_environment_config().
    """

    def __init__(self, app: ImpulseConfig):
        self.app = app
        self.channel_manager = ChannelManager()

        self.INCIDENT_ACTUAL_VERSION = INCIDENT_SCHEMA_VERSION
        self.check_updates = True

    @property
    def incident(self):
        return self.app.incident

    @property
    def messenger(self):
        return self.app.messenger

    @property
    def ui_config(self):
        return self.app.ui


_config: UnifiedConfig | None = None


def get_config() -> UnifiedConfig:
    """
    Get the global configuration instance.
    """
    global _config
    if _config is None:
        _config = load_unified_config()
    return _config


def load_unified_config(exit_on_error: bool = True) -> UnifiedConfig:
    try:
        env_config = get_environment_config()
        config_path = env_config.config_file_path
        validated_config, _ = load_and_validate_config(config_path)
        return UnifiedConfig(app=validated_config)

    except Exception as error:
        if not exit_on_error:
            logger.warning("Config load failed", extra={'error': str(error)})
            raise
        logger.error("Config load failed", extra={'error': str(error)})
        raise SystemExit(1) from error


def publish_config(config: UnifiedConfig) -> None:
    global _config
    _config = config


def validate_config_only():
    get_config()
    logger.info("Configuration valid")
