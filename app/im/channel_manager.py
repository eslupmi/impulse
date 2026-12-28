from collections.abc import Iterable
from typing import Any

from app.logging import logger


class ChannelManager:
    """Channel bindings for one validated configuration."""
    
    def __init__(self):
        self._channels: dict[str | int, str] = {}

    def get_channel_name_by_id(self, channel_id: str | int) -> str | None:
        return self._channels.get(channel_id)

    @staticmethod
    def _resolve_channel_entry(channel, channels_config, default_channel):
        channel_id = ChannelManager._get_channel_id(channels_config.get(channel))
        if channel_id is not None:
            return {'id': channel_id}
        missing = channel not in channels_config
        message = 'Channel not defined' if missing else 'Channel has no `id`. Using default channel instead'
        logger.warning(message, extra={'channel': channel})
        fallback = ChannelManager._get_channel_id(channels_config.get(default_channel))
        if fallback is None:
            logger.error('Default channel not found in configuration', extra={'channel': default_channel})
            fallback = default_channel if missing else channel
        return {'id': fallback}

    def initialize(self, channels_list: Iterable[str], channels_config: dict[str, Any], default_channel: str) -> dict[str, dict]:
        logger.debug('Checking all channels defined')

        channels_dict = {
            channel: self._resolve_channel_entry(channel, channels_config, default_channel)
            for channel in dict.fromkeys([*channels_config, *channels_list])
        }
        
        # A channel still names open incidents even if its route has been removed.
        self._channels = {data['id']: name for name, data in channels_dict.items()}
        return channels_dict

    ### PRIVATE METHODS ###

    @staticmethod
    def _get_channel_id(channel_obj):
        """Extract channel ID from either a typed channel object or a dictionary"""
        if hasattr(channel_obj, 'id'):
            return channel_obj.id
        elif isinstance(channel_obj, dict):
            return channel_obj.get('id')
        else:
            return None
