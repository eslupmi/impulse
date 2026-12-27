"""Community chains run all steps without evaluating Enterprise conditions."""
from app.logging import logger


def validate_step(step):
    expression = step.get('if') if isinstance(step, dict) else getattr(step, 'condition', None)
    if expression is not None:
        if not isinstance(expression, str):
            raise ValueError("Chain step condition must be a string")
        logger.warning("Enterprise feature 'Conditional Chain' is ignored in the Community edition; chain step runs unconditionally")


def matches_step(step, _labels):
    validate_step(step)
    return True
