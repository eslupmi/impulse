import argparse

from app.logging import logger
from app.maintenance.store import get_maintenance_store
from app.migrator import (
    MaintenanceMigrator,
    downgrade_incidents,
    resolve_downgrade_targets,
)


def parse_arguments():
    parser = argparse.ArgumentParser(description="IMPulse - Incident Management Platform")
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        '--check',
        action='store_true',
        help='Validate configuration and exit'
    )
    group.add_argument(
        '--downgrade',
        nargs='?',
        const='',
        default=None,
        metavar='VERSION',
        help='Downgrade incident and maintenance files one schema step, or to VERSION, and exit',
    )
    return parser.parse_args()


def downgrade(version_arg: str | None) -> None:
    try:
        incident_target, maintenance_target = resolve_downgrade_targets(version_arg)
    except ValueError as e:
        logger.error(str(e))
        raise SystemExit(1) from e

    downgrade_incidents(incident_target)

    store = get_maintenance_store()
    logger.info(f"Downgrading maintenance windows to {maintenance_target}")
    MaintenanceMigrator().downgrade(store, maintenance_target)
    logger.info(f"Downgrade to {maintenance_target} complete")
