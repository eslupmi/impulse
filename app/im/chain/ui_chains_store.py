import json
import os
import re
import threading
from datetime import UTC, datetime, timedelta
from typing import Any

from icalendar import Calendar, Component, Event
from pydantic import TypeAdapter, ValidationError

from app.config.config import get_config
from app.config.environment import get_environment_config
from app.edition import EDITION
from app.im.chain.conditions import validate_steps
from app.logging import logger
from app.storage import S3Storage, get_storage
from app.time import unix_sleep_to_timedelta
from messenger_api.schema import SimpleChainStep

_STEPS_ADAPTER: TypeAdapter[list[SimpleChainStep] | None] = TypeAdapter(list[SimpleChainStep] | None)


def _chain_name_to_filename(chain_name: str) -> str:
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in (chain_name or ""))
    return (safe.strip("_") or "chain") + ".ics"


def _days_in_month(year: int, month: int) -> int:
    return [31, 29 if year % 4 == 0 and (year % 100 != 0 or year % 400 == 0) else 28,
            31, 30, 31, 30, 31, 31, 30, 31, 30, 31][month - 1]


def _next_monthly(base_start: datetime, current_start: datetime) -> datetime:
    year = current_start.year + (1 if current_start.month == 12 else 0)
    month = 1 if current_start.month == 12 else current_start.month + 1
    day = min(base_start.day, _days_in_month(year, month))
    return current_start.replace(year=year, month=month, day=day)


def _next_yearly(base_start: datetime, current_start: datetime) -> datetime:
    year = current_start.year + 1
    day = base_start.day
    month = base_start.month
    if month == 2 and day == 29 and not (year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)):
        day = 28
    return current_start.replace(year=year, month=month, day=day)


def _next_occurrence_start(base_start: datetime, current_start: datetime, repeat: str) -> datetime:
    if repeat == "daily":
        return current_start + timedelta(days=1)
    if repeat == "weekly":
        return current_start + timedelta(days=7)
    if repeat == "monthly":
        return _next_monthly(base_start, current_start)
    if repeat == "yearly":
        return _next_yearly(base_start, current_start)
    return current_start + timedelta(days=1)


def _ical_dt_to_iso(dt) -> str:
    if hasattr(dt, 'isoformat'):
        iso_str = dt.isoformat()
        if not iso_str.endswith('Z') and '+' not in iso_str and '-' not in iso_str[-6:]:
            iso_str += 'Z'
        return iso_str
    return str(dt)


def _parse_steps_description(description) -> list[dict[str, Any]] | None:
    if not description:
        return None
    try:
        return json.loads(str(description))
    except json.JSONDecodeError:
        return None


def _parse_x_priority(x_priority) -> int | None:
    if not x_priority:
        return None
    try:
        return int(str(x_priority))
    except (ValueError, TypeError):
        return None


def _occurrence_overlaps_range(
    occurrence_start: datetime,
    duration: timedelta,
    repeat_end: datetime | None,
    range_start: datetime,
    range_end: datetime,
) -> bool:
    occurrence_end = occurrence_start + duration
    if repeat_end and occurrence_end > repeat_end:
        return False
    return range_start < occurrence_end and range_end > occurrence_start


class InvalidShiftSteps(ValueError):
    """Only expose fixed messages. Validation errors can include the entire input."""

    def __init__(self, error: ValueError):
        if isinstance(error, ValidationError):
            detail = "Invalid shift steps. Check each action and its value."
        elif EDITION == "community":
            detail = "Conditional chain steps require the Enterprise edition."
        elif isinstance(error.__cause__, re.error):
            detail = "Invalid regular expression in Run if."
        else:
            detail = 'Invalid Run if condition. Use a comparison such as severity != "warning".'
        super().__init__(detail)


class UIChainsStore:
    def __init__(self):
        env_config = get_environment_config()
        self._storage = get_storage(env_config)
        self.ui_chains_dir = os.path.join(env_config.storage_root, "ui_chains")
        self._storage.makedirs(self.ui_chains_dir)
        self._lock = threading.Lock()

    def _calendar_path(self, chain_name: str) -> str:
        return os.path.join(self.ui_chains_dir, _chain_name_to_filename(chain_name))

    @staticmethod
    def _validate_shifts(shifts: list[dict[str, Any]]) -> None:
        for shift in shifts:
            steps = _STEPS_ADAPTER.validate_python(shift.get("steps"))
            validate_steps(steps)

    def validate_persisted_steps(self) -> list[str]:
        if not self._storage.exists(self.ui_chains_dir):
            return []
        with self._lock:
            chain_names = [filename[:-4] for filename in self._storage.listdir(self.ui_chains_dir) if filename.endswith(".ics")]
            for chain_name in chain_names:
                try:
                    self._validate_shifts(self._read_shifts_from_disk(chain_name))
                except ValueError as exc:
                    logger.error("Invalid saved UI chain", extra={"chain": chain_name, "error": str(exc)})
                    raise ValueError(f"Invalid saved UI chain '{chain_name}': {exc}") from exc
            return chain_names

    def load_shifts(self, chain_name: str) -> list[dict[str, Any]]:
        if not chain_name:
            return []
        with self._lock:
            shifts = self._read_shifts_from_disk(chain_name)
            logger.debug("Loaded ui chains", extra={"chain": chain_name, "count": len(shifts)})
            return self.recalculate_priorities(shifts)

    def prune_expired_shifts(self, chain_name: str, now: datetime | None = None) -> int:
        if not chain_name:
            return 0
        with self._lock:
            shifts = self._read_shifts_from_disk(chain_name)
            try:
                self._validate_shifts(shifts)
            except ValueError as exc:
                logger.warning("Cannot prune invalid UI chain", extra={"chain": chain_name, "error": str(exc)})
                return 0
            if not shifts:
                return 0
            retained, expired = self._partition_by_retention(shifts, now)
            if not expired:
                return 0
            self._write_shifts(chain_name, retained)
            logger.info(
                "Pruned expired ui chain shifts",
                extra={"chain": chain_name, "removed": len(expired)},
            )
            return len(expired)

    def prune_all(self, now: datetime | None = None) -> int:
        removed = 0
        for chain_name in self.validate_persisted_steps():
            removed += self.prune_expired_shifts(chain_name, now)
        return removed

    def filter_retained_shifts(
        self, shifts: list[dict[str, Any]], now: datetime | None = None
    ) -> list[dict[str, Any]]:
        retained, _ = self._partition_by_retention(shifts, now)
        return retained

    def _read_shifts_from_disk(self, chain_name: str) -> list[dict[str, Any]]:
        path = self._calendar_path(chain_name)
        try:
            with self._storage.open(path, "rb") as f:
                cal = Calendar.from_ical(f.read().decode())

            shifts = []
            for component in cal.walk():
                if component.name == "VEVENT":
                    shift = self._ical_event_to_chain(component)
                    if shift:
                        shifts.append(shift)
            return shifts
        except FileNotFoundError:
            return []
        except Exception as e:
            logger.error("Failed to load ui chains", extra={"error": str(e), "chain": chain_name})
            if isinstance(self._storage, S3Storage) and isinstance(e, OSError):
                raise
            return []

    def _write_shifts(self, chain_name: str, shifts: list[dict[str, Any]]) -> bool:
        path = self._calendar_path(chain_name)
        try:
            cal = Calendar()
            cal.add("prodid", "-//IMPulse//impulse.calendar//EN")
            cal.add("version", "2.0")
            cal.add("calscale", "GREGORIAN")
            cal.add("method", "PUBLISH")

            for shift in shifts:
                event = self._chain_to_ical_event(shift)
                if event:
                    cal.add_component(event)

            with self._storage.open(path, "wb") as f:
                f.write(cal.to_ical())

            logger.debug("Saved ui chains", extra={"chain": chain_name, "count": len(shifts)})
            return True
        except Exception as e:  # noqa: BLE001
            logger.error("Failed to save ui chains", extra={"error": str(e), "chain": chain_name})
            return False

    def _retention_cutoff(self, now: datetime) -> datetime:
        config = get_config()
        retention = unix_sleep_to_timedelta(config.incident.timeouts.get("closed"))
        return now - retention

    def _partition_by_retention(
        self, shifts: list[dict[str, Any]], now: datetime | None = None
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        now = now or datetime.now(UTC)
        if now.tzinfo is None:
            now = now.replace(tzinfo=UTC)
        cutoff = self._retention_cutoff(now)
        retained = []
        expired = []
        for shift in shifts:
            if self._is_shift_expired(shift, cutoff):
                expired.append(shift)
            else:
                retained.append(shift)
        return retained, expired

    def _is_shift_expired(self, shift: dict[str, Any], cutoff: datetime) -> bool:
        start = self._parse_datetime(shift.get("start"))
        if start is None:
            return True
        effective_end = self._shift_effective_end(shift)
        if effective_end is None:
            return False
        return effective_end < cutoff

    def _shift_effective_end(self, shift: dict[str, Any]) -> datetime | None:
        start = self._parse_datetime(shift.get("start"))
        if start is None:
            return None

        end = self._parse_datetime(shift.get("end")) or (start + timedelta(days=1))
        repeat = shift.get("repeat")
        if not repeat:
            return end

        repeat_end = self._parse_datetime(shift.get("repeatEnd")) if shift.get("repeatEnd") else None
        if repeat_end is None:
            return None

        duration = end - start
        occurrence_start = start
        occurrence_end = end
        last_end = occurrence_end
        while occurrence_start <= repeat_end:
            if occurrence_end > repeat_end:
                break
            last_end = occurrence_end
            occurrence_start = self._next_occurrence_start(start, occurrence_start, repeat)
            occurrence_end = occurrence_start + duration
        return last_end

    def get_steps_for_now(self, chain_name: str, now: datetime | None = None) -> list[dict[str, Any]]:
        shifts = self.load_shifts(chain_name)
        self._validate_shifts(shifts)
        if not shifts:
            return []

        now = now or datetime.now(UTC)
        if now.tzinfo is None:
            now = now.replace(tzinfo=UTC)

        active = []
        for shift in shifts:
            if self._is_chain_active_now(shift, now):
                active.append(shift)

        if not active:
            return []

        active.sort(key=lambda c: c.get("priority", 2))
        steps = active[0].get("steps")
        return steps if isinstance(steps, list) else []

    def upsert_shift(
        self, chain_name: str, payload, *, raise_on_invalid: bool = False
    ) -> tuple[bool, list[dict[str, Any]]]:
        if not chain_name:
            return False, []
        with self._lock:
            existing = self._read_shifts_from_disk(chain_name)
            if not isinstance(payload, dict) or not payload.get("id"):
                return False, existing
            try:
                self._validate_shifts([*existing, payload])
            except ValueError as exc:
                error = InvalidShiftSteps(exc)
                logger.warning("Invalid UI chain step", extra={"chain": chain_name, "error": str(error)})
                if raise_on_invalid:
                    raise error from exc
                return False, existing
            shift = {**payload, "id": str(payload["id"])}
            merged = []
            replaced = False
            for existing_shift in existing:
                if existing_shift.get("id") == shift["id"]:
                    if replaced:
                        continue
                    merged.append(shift)
                    replaced = True
                else:
                    merged.append(existing_shift)
            if not replaced:
                merged.append(shift)
            return self._commit_shifts(chain_name, existing, merged)

    def delete_shift(self, chain_name: str, shift_id: str) -> tuple[bool, list[dict[str, Any]]]:
        if not chain_name:
            return False, []
        with self._lock:
            existing = self._read_shifts_from_disk(chain_name)
            try:
                self._validate_shifts(existing)
            except ValueError as exc:
                logger.warning("Cannot delete from invalid UI chain", extra={"chain": chain_name, "error": str(exc)})
                return False, existing
            remaining = [shift for shift in existing if shift.get("id") != str(shift_id)]
            if len(remaining) == len(existing):
                return True, self.recalculate_priorities(existing)
            return self._commit_shifts(chain_name, existing, remaining)

    def _commit_shifts(
        self, chain_name: str, existing: list[dict[str, Any]], shifts: list[dict[str, Any]]
    ) -> tuple[bool, list[dict[str, Any]]]:
        recalculated = self.recalculate_priorities(self.filter_retained_shifts(shifts))
        if not self._write_shifts(chain_name, recalculated):
            return False, existing
        return True, recalculated

    def _chain_to_ical_event(self, chain: dict[str, Any]) -> Event | None:
        try:
            event = Event()

            event.add("uid", chain.get("id", ""))
            event.add("summary", chain.get("title", "UI Chain"))

            start = chain.get("start")
            if start:
                start_dt = self._parse_datetime(start)
                if start_dt:
                    event.add("dtstart", start_dt)

            end = chain.get("end")
            if end:
                end_dt = self._parse_datetime(end)
                if end_dt:
                    event.add("dtend", end_dt)

            event.add("dtstamp", datetime.now(UTC))

            repeat = chain.get("repeat")
            if repeat:
                rrule = self._repeat_to_rrule(repeat)
                if rrule:
                    event.add("rrule", rrule)

            repeatEnd = chain.get("repeatEnd")
            if repeatEnd:
                repeatEnd_dt = self._parse_datetime(repeatEnd)
                if repeatEnd_dt:
                    event.add("x-repeat-end", repeatEnd_dt)

            steps = chain.get("steps")
            if steps:
                event.add("description", json.dumps(steps))

            priority = chain.get("priority")
            if priority is not None:
                event.add("x-priority", str(priority))

            return event
        except Exception as e:  # noqa: BLE001
            logger.error("Failed to convert chain to iCal event", extra={"error": str(e), "chain_id": chain.get("id")})
            return None

    def _ical_event_to_chain(self, event: Component) -> dict[str, Any] | None:
        try:
            chain: dict[str, Any] = {}

            uid = event.get("uid")
            if uid:
                chain["id"] = str(uid)

            summary = event.get("summary")
            if summary:
                chain["title"] = str(summary)
            else:
                chain["title"] = ""

            dtstart = event.get("dtstart")
            if dtstart:
                dt = dtstart.dt if hasattr(dtstart, "dt") else dtstart
                chain["start"] = _ical_dt_to_iso(dt)

            dtend = event.get("dtend")
            if dtend:
                dt = dtend.dt if hasattr(dtend, "dt") else dtend
                chain["end"] = _ical_dt_to_iso(dt)
            else:
                chain["end"] = None

            rrule = event.get("rrule")
            if rrule:
                chain["repeat"] = self._rrule_to_repeat(rrule)
            else:
                chain["repeat"] = None

            x_repeat_end = event.get("x-repeat-end")
            if x_repeat_end:
                dt = x_repeat_end.dt if hasattr(x_repeat_end, "dt") else x_repeat_end
                chain["repeatEnd"] = _ical_dt_to_iso(dt)
            else:
                chain["repeatEnd"] = None

            chain["steps"] = _parse_steps_description(event.get("description"))
            chain["priority"] = _parse_x_priority(event.get("x-priority"))

            return chain
        except Exception as e:  # noqa: BLE001
            logger.error("Failed to convert iCal event to chain", extra={"error": str(e)})
            return None

    def _parse_datetime(self, dt_str: str | None) -> datetime | None:
        if isinstance(dt_str, datetime):
            return dt_str
        if not dt_str:
            return None

        try:
            if dt_str.endswith("Z"):
                dt_str = dt_str[:-1] + "+00:00"
            return datetime.fromisoformat(dt_str)
        except ValueError:
            try:
                return datetime.strptime(dt_str, "%Y-%m-%dT%H:%M:%S.%f%z")
            except ValueError:
                return None

    def _is_chain_active_now(self, chain: dict[str, Any], now: datetime) -> bool:
        start = self._parse_datetime(chain.get("start"))
        if start is None:
            return False
        end = self._parse_datetime(chain.get("end")) or (start + timedelta(days=1))
        repeat_end = self._parse_datetime(chain.get("repeatEnd")) if chain.get("repeatEnd") else None
        repeat = chain.get("repeat")

        if not repeat:
            return start <= now < end

        occurrence_start = start
        occurrence_end = end
        duration = end - start
        while occurrence_start <= now:
            if repeat_end and occurrence_end > repeat_end:
                return False
            if occurrence_start <= now < occurrence_end:
                return True
            occurrence_start = self._next_occurrence_start(start, occurrence_start, repeat)
            occurrence_end = occurrence_start + duration
        return False

    @staticmethod
    def _next_occurrence_start(base_start: datetime, current_start: datetime, repeat: str) -> datetime:
        return _next_occurrence_start(base_start, current_start, repeat)

    def recalculate_priorities(self, chains: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {**c, "priority": self._calculate_new_priority(c, self._find_overlapping_chains_for_chain(chains, c, c.get("id")))}
            for c in chains
        ]

    def _find_overlapping_chains_for_chain(
        self, chains: list[dict[str, Any]], candidate_chain: dict[str, Any], exclude_id: str | None = None
    ) -> list[dict[str, Any]]:
        if not candidate_chain.get("start"):
            return []
        normalized = {
            **candidate_chain,
            "end": candidate_chain.get("end"),
            "repeat": candidate_chain.get("repeat") or None,
            "repeatEnd": (candidate_chain.get("repeatEnd") or None) if candidate_chain.get("repeat") else None,
        }
        out = []
        for chain in chains:
            if exclude_id and chain.get("id") == exclude_id:
                continue
            if not chain.get("start"):
                continue
            if self._do_chains_overlap(normalized, chain):
                out.append(chain)
        return out

    def _do_chains_overlap(self, first_chain: dict[str, Any], second_chain: dict[str, Any]) -> bool:
        fs = self._parse_datetime(first_chain["start"])
        ss = self._parse_datetime(second_chain["start"])
        if fs is None or ss is None:
            return False
        fe = self._parse_datetime(first_chain.get("end")) or (fs + timedelta(days=1))
        se = self._parse_datetime(second_chain.get("end")) or (ss + timedelta(days=1))
        return self._does_chain_overlap_range(first_chain, ss, se) or self._does_chain_overlap_range(second_chain, fs, fe)

    def _does_chain_overlap_range(
        self, chain: dict[str, Any], range_start: datetime, range_end: datetime
    ) -> bool:
        chain_start = self._parse_datetime(chain["start"])
        if chain_start is None:
            return False
        chain_end = self._parse_datetime(chain.get("end")) or (chain_start + timedelta(days=1))
        duration = chain_end - chain_start
        repeat = chain.get("repeat")
        if not repeat:
            return range_start < chain_end and range_end > chain_start
        repeat_end = self._parse_datetime(chain["repeatEnd"]) if chain.get("repeatEnd") else None
        if repeat_end and chain_start >= repeat_end:
            return False

        if _occurrence_overlaps_range(chain_start, duration, repeat_end, range_start, range_end):
            return True
        current_start = chain_start
        max_occurrences = 520
        base_start = chain_start
        for _ in range(max_occurrences):
            next_start = _next_occurrence_start(base_start, current_start, repeat)
            if repeat_end:
                next_end = next_start + duration
                if next_end > repeat_end:
                    break
            if next_start >= range_end:
                break
            if _occurrence_overlaps_range(next_start, duration, repeat_end, range_start, range_end):
                return True
            current_start = next_start
        return False

    @staticmethod
    def _calculate_new_priority(chain: dict[str, Any], overlapping_chains: list[dict[str, Any]]) -> int:
        if not overlapping_chains:
            return 2
        has_repeat = bool(chain.get("repeat"))
        overlapping_has_repeat = any(c.get("repeat") for c in overlapping_chains)
        if has_repeat or overlapping_has_repeat:
            return 2 if has_repeat else 1
        chain_id = chain.get("id") or ""
        overlapping_ids = [c.get("id") or "" for c in overlapping_chains if c.get("id")]
        if not overlapping_ids:
            return 2
        max_id = max(overlapping_ids)
        return 1 if chain_id >= max_id else 2

    def _repeat_to_rrule(self, repeat: str) -> dict | None:
        repeat_map = {
            "daily": {"FREQ": "DAILY"},
            "weekly": {"FREQ": "WEEKLY"},
            "monthly": {"FREQ": "MONTHLY"},
            "yearly": {"FREQ": "YEARLY"},
        }
        return repeat_map.get(repeat.lower()) if repeat else None

    def _rrule_to_repeat(self, rrule) -> str | None:
        if not rrule:
            return None

        freq = None
        if hasattr(rrule, "get"):
            freq_list = rrule.get("FREQ")
            if freq_list:
                freq = freq_list[0] if isinstance(freq_list, list) else freq_list
        elif hasattr(rrule, "to_ical"):
            rrule_str = rrule.to_ical().decode("utf-8")
            if "FREQ=DAILY" in rrule_str:
                return "daily"
            elif "FREQ=WEEKLY" in rrule_str:
                return "weekly"
            elif "FREQ=MONTHLY" in rrule_str:
                return "monthly"
            elif "FREQ=YEARLY" in rrule_str:
                return "yearly"

        if freq:
            freq_map = {
                "DAILY": "daily",
                "WEEKLY": "weekly",
                "MONTHLY": "monthly",
                "YEARLY": "yearly",
            }
            return freq_map.get(str(freq).upper())

        return None


ui_chains_store = UIChainsStore()
