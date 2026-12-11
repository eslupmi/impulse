"""Queue-related constants"""


class QueueItemType:
    """Constants for queue item types"""
    UPDATE_STATUS = 'update_status'
    STATUS_CHECK = 'status_check'
    UPDATE_MESSAGE = 'update_message'
    CHAIN_STEP = 'chain_step'
    ALERT = 'alert'
    UNFREEZE = 'unfreeze'
    UNFREEZE_ALERT = 'unfreeze_alert'
    UPDATE_USER = 'update_user'
    MAINTENANCE_START = 'maintenance_start'
    MAINTENANCE_END = 'maintenance_end'
    PRESENTATION = 'presentation'
