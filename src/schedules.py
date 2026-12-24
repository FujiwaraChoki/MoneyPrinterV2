import re

from datetime import datetime, timedelta
from typing import List, Optional
from uuid import uuid4

from accounts import check_firefox_access
from cache import editing_entries, get_account, get_schedules_cache_path, load_entries
from status import warning

PLATFORMS = ("youtube", "twitter")
MODES = ("publish", "draft")

# last_status is None, one of these, or "failed: <reason>"
RUNNING = "running"
SUCCESS = "success"

TIME_PATTERN = re.compile(r"([01]?[0-9]|2[0-3]):([0-5][0-9])")


class ScheduleNotFoundError(KeyError):
    """
    Raised when there is no schedule with an ID.
    """

    def __str__(self) -> str:
        return f"There is no schedule with the ID '{self.args[0]}'."


def now_text() -> str:
    """
    Gets the current time the way it is stored.

    Returns:
        time (str): ISO 8601 with the time zone
    """
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _to_local(text: Optional[str]) -> datetime:
    """
    Converts a stored time.

    Args:
        text (str | None): ISO 8601

    Returns:
        time (datetime): Local time without time zone, the minimum if there is none
    """
    try:
        return datetime.fromisoformat(text).astimezone().replace(tzinfo=None)
    except (TypeError, ValueError, OverflowError):
        return datetime.min


def clean_times(times: object) -> List[str]:
    """
    Checks the times of day of a schedule.

    Args:
        times (object): Times like "9:30" or "18:00"

    Returns:
        times (List[str]): The times as HH:MM, sorted and without duplicates

    Raises:
        ValueError: If there is no time or one of them is not usable
    """
    if not isinstance(times, (list, tuple)) or not times:
        raise ValueError("A schedule needs at least one time of day.")

    cleaned = set()
    for time in times:
        match = TIME_PATTERN.fullmatch(time.strip()) if isinstance(time, str) else None
        if not match:
            raise ValueError(f"'{time}' is not a time of day. Expected HH:MM, for example 18:00.")
        cleaned.add(f"{int(match.group(1)):02}:{match.group(2)}")

    return sorted(cleaned)


def _check(schedule: dict) -> dict:
    """
    Checks a schedule.

    Args:
        schedule (dict): The schedule

    Returns:
        schedule (dict): The schedule with cleaned times

    Raises:
        ValueError: If a value is not usable
    """
    if schedule["platform"] not in PLATFORMS:
        raise ValueError(f"Unknown platform '{schedule['platform']}'. Use: {', '.join(PLATFORMS)}.")
    if not isinstance(schedule["account_id"], str) or not schedule["account_id"]:
        raise ValueError("A schedule needs an account.")
    if schedule["mode"] not in MODES:
        raise ValueError(f"Unknown mode '{schedule['mode']}'. Use: {', '.join(MODES)}.")
    if schedule["platform"] == "twitter" and schedule["mode"] == "draft":
        raise ValueError("Drafts only exist for YouTube, a Twitter schedule can only publish.")
    if not isinstance(schedule["enabled"], bool):
        raise ValueError("'enabled' must be true or false.")

    return {**schedule, "times": clean_times(schedule["times"])}


def list_schedules() -> List[dict]:
    """
    Gets all schedules. Entries that were broken by hand are reported and left out.

    Returns:
        schedules (List[dict]): The schedules, in the order they were added
    """
    defaults = {"mode": "publish", "enabled": True, "last_run": None, "last_status": None}
    schedules = []

    for entry in load_entries(get_schedules_cache_path(), "schedules"):
        try:
            if not entry["id"] or not isinstance(entry["id"], str):
                raise ValueError("it has no ID")
            missing = {name: value for name, value in defaults.items() if name not in entry}
            schedules.append(_check({**entry, **missing}))
        except (KeyError, TypeError, ValueError) as e:
            warning(f"Ignoring a broken entry in {get_schedules_cache_path()}: {e}")

    return schedules


def get_schedule(schedule_id: str) -> Optional[dict]:
    """
    Gets a single schedule.

    Args:
        schedule_id (str): The schedule ID

    Returns:
        schedule (dict | None): The schedule, None if there is no such schedule
    """
    for schedule in list_schedules():
        if schedule["id"] == schedule_id:
            return schedule

    return None


def _check_can_publish(schedule: dict) -> None:
    """
    Checks that a schedule will be able to publish, instead of failing every day.

    Args:
        schedule (dict): The schedule

    Returns:
        None

    Raises:
        ValueError: If its account has no usable Firefox profile
    """
    account = get_account(schedule["platform"], schedule["account_id"])
    if account is not None and schedule["enabled"] and schedule["mode"] == "publish":
        check_firefox_access(account)


def add_schedule(platform: str, account_id: str, times: List[str], mode: str = "publish") -> dict:
    """
    Adds a daily schedule. It runs while a process with the scheduler is open.

    Args:
        platform (str): "youtube" or "twitter"
        account_id (str): The account UUID
        times (List[str]): Times of day ("HH:MM")
        mode (str): "publish", or "draft" to only create YouTube drafts

    Returns:
        schedule (dict): The new schedule

    Raises:
        ValueError: If a value is not usable
    """
    schedule = _check({
        "id": uuid4().hex[:12],
        "platform": platform,
        "account_id": account_id,
        "times": times,
        "mode": mode,
        "enabled": True,
        "last_run": None,
        "last_status": None,
        # Times before the last change are not caught up
        "changed": now_text(),
    })
    _check_can_publish(schedule)

    with editing_entries(get_schedules_cache_path(), "schedules") as entries:
        entries.append(schedule)

    return schedule


def update_schedule(schedule_id: str, **fields) -> dict:
    """
    Changes a schedule.

    Args:
        schedule_id (str): The schedule ID
        **fields: New values for platform, account_id, times, mode, enabled, last_run
            or last_status

    Returns:
        schedule (dict): The changed schedule

    Raises:
        ScheduleNotFoundError: If there is no such schedule
        ValueError: If a field is unknown or its value is not usable
    """
    results = {"last_run", "last_status"}
    settings = {"platform", "account_id", "times", "mode", "enabled"}
    unknown = sorted(set(fields) - settings - results)
    if unknown:
        raise ValueError(f"A schedule has no editable field '{unknown[0]}'.")

    with editing_entries(get_schedules_cache_path(), "schedules") as entries:
        for index, entry in enumerate(entries):
            if isinstance(entry, dict) and entry.get("id") == schedule_id:
                defaults = {
                    "platform": "", "account_id": "", "times": [], "mode": "publish",
                    "enabled": True, "last_run": None, "last_status": None,
                }
                schedule = _check({**defaults, **entry, **fields})
                if {"account_id", "mode", "enabled"} & set(fields):
                    _check_can_publish(schedule)
                if settings & set(fields):
                    schedule["changed"] = now_text()
                entries[index] = schedule
                return schedule

        raise ScheduleNotFoundError(schedule_id)


def remove_schedule(schedule_id: str) -> None:
    """
    Removes a schedule. If it is running right now, it finishes.

    Args:
        schedule_id (str): The schedule ID

    Returns:
        None

    Raises:
        ScheduleNotFoundError: If there is no such schedule
    """
    with editing_entries(get_schedules_cache_path(), "schedules") as entries:
        remaining = [
            entry for entry in entries
            if not isinstance(entry, dict) or entry.get("id") != schedule_id
        ]
        if len(remaining) == len(entries):
            raise ScheduleNotFoundError(schedule_id)
        entries[:] = remaining


def _occurrences(schedule: dict, day: datetime) -> List[datetime]:
    """
    Gets the times of a schedule on one day.

    Args:
        schedule (dict): The schedule
        day (datetime): Any time of that day

    Returns:
        times (List[datetime]): The times, in order
    """
    return [
        day.replace(hour=int(time[:2]), minute=int(time[3:]), second=0, microsecond=0)
        for time in schedule["times"]
    ]


def get_next_run(schedule: dict, now: Optional[datetime] = None) -> Optional[datetime]:
    """
    Gets the time of the next run of a schedule, provided that the scheduler is open then.

    Args:
        schedule (dict): The schedule
        now (datetime | None): The local time to start from, by default the current one

    Returns:
        next_run (datetime | None): Local time, None if the schedule is disabled
    """
    if not schedule["enabled"]:
        return None

    now = now or datetime.now()
    times = _occurrences(schedule, now) + _occurrences(schedule, now + timedelta(days=1))
    return next(time for time in times if time > now)


def get_due_time(
    schedule: dict, runner_since: datetime, now: Optional[datetime] = None
) -> Optional[datetime]:
    """
    Tells whether a schedule has to run now. Several missed times, for example while the
    computer was asleep, lead to a single run.

    Args:
        schedule (dict): The schedule
        runner_since (datetime): Earlier times are not caught up
        now (datetime | None): The current local time

    Returns:
        due (datetime | None): The time it should have started, None if it is not due
    """
    if not schedule["enabled"]:
        return None

    now = now or datetime.now()
    times = _occurrences(schedule, now - timedelta(days=1)) + _occurrences(schedule, now)
    latest = max(time for time in times if time <= now)

    done_until = [_to_local(schedule["last_run"]), _to_local(schedule.get("changed"))]
    # The clock was wrong back then. Waiting for that time could take years.
    done_until = [time for time in done_until if time <= now + timedelta(days=1)]

    return latest if latest > max([*done_until, runner_since]) else None
