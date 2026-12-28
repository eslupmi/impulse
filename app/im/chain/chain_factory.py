from app.im.chain.chain import Chain
from app.im.chain.google_calendar_chain import GoogleCalendarChain
from app.im.chain.schedule_chain import ScheduleChain
from app.logging import logger
from messenger_api.schema import CloudChain
from messenger_api.schema import ScheduleChain as ScheduleChainType


class ChainFactory:
    @classmethod
    def _create_chain(cls, name: str, config: ScheduleChainType | CloudChain | list, registries: dict):
        if isinstance(config, dict) and config.get('type') == 'ui':
            return None
        if isinstance(config, CloudChain) and config.provider == 'google':
            return GoogleCalendarChain(name, config, registries=registries)
        if isinstance(config, ScheduleChainType):
            return ScheduleChain(name, config.timezone, config.schedule)
        if isinstance(config, list):
            return Chain(name, config)
        raise ValueError(f"Unknown chain type '{config.type.value}' for chain '{name}'. Check impulse.yml")

    @classmethod
    def generate(cls, chains_dict, users=None, user_groups=None, groups=None, webhooks=None):
        logger.info('Creating chains')
        registries = {
            'users': users or {},
            'user_groups': user_groups or {},
            'groups': groups or {},
            'webhooks': webhooks or {},
            'chains': chains_dict or {},
        }
        chains = {}
        for name, config in chains_dict.items():
            chain = cls._create_chain(name, config, registries)
            if chain is not None:
                chains[name] = chain
        return chains
