"""Shared chain callers use the selected edition's small condition policy."""
from importlib import import_module

from app.edition import EDITION

_policy = import_module(f'{EDITION}.app.im.chain.conditions')
validate_step = _policy.validate_step
matches_step = _policy.matches_step


def validate_steps(steps):
    for step in steps or []:
        validate_step(step)
