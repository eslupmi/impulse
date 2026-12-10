import re
from typing import Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    StrictStr,
    field_validator,
    model_validator,
)

FREEZE_OPTIONS = ("tomorrow", "next_monday", "month", "6months")


class AssignmentRequest(BaseModel):
    user_id: StrictStr


def _require_rfc3339(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[Zz]|[+-]\d{2}:\d{2})", value,
    ):
        raise ValueError("until must be an RFC3339 string")
    return value


class FreezeRequest(BaseModel):
    until: AwareDatetime

    @field_validator("until", mode="before")
    @classmethod
    def require_rfc3339(cls, value):
        return _require_rfc3339(value)


class AlertFreezeRequest(BaseModel):
    """Freeze end: an explicit RFC3339 `until` or a UI preset `freeze_option`."""
    until: AwareDatetime | None = None
    freeze_option: Literal["tomorrow", "next_monday", "month", "6months"] | None = None

    @field_validator("until", mode="before")
    @classmethod
    def require_rfc3339(cls, value):
        return None if value is None else _require_rfc3339(value)

    @model_validator(mode="after")
    def require_one_option(self):
        if (self.until is None) == (self.freeze_option is None):
            raise ValueError("exactly one of until and freeze_option is required")
        return self
