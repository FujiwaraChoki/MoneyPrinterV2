import json
from datetime import datetime, timedelta

import pytest

from automation_project import add_youtube_account, use_folder

import cache
import schedules

NOON = datetime(2026, 3, 10, 12, 0)


@pytest.fixture
def project(tmp_path, monkeypatch):
    return use_folder(monkeypatch, tmp_path)


def make(**fields):
    return {
        "id": "s", "platform": "youtube", "account_id": "yt-1", "times": ["10:00", "18:00"],
        "mode": "publish", "enabled": True, "last_run": None, "last_status": None, **fields,
    }


def stored(time):
    return time.astimezone().isoformat()


def test_schedules_are_kept_on_disk(project):
    added = schedules.add_schedule("youtube", "yt-1", ["18:00", "9:05", "18:00"], "draft")

    assert added["times"] == ["09:05", "18:00"]
    assert (added["enabled"], added["last_run"], added["last_status"]) == (True, None, None)
    assert json.loads((project / ".mp" / "schedules.json").read_text())["schedules"] == [added]
    assert schedules.list_schedules() == [added]
    assert schedules.get_schedule(added["id"]) == added
    assert schedules.get_schedule("nope") is None


@pytest.mark.parametrize("platform, account_id, times, mode, message", [
    ("facebook", "a", ["10:00"], "publish", "Unknown platform"),
    ("youtube", "", ["10:00"], "publish", "needs an account"),
    ("youtube", "a", [], "publish", "at least one time"),
    ("youtube", "a", "10:00", "publish", "at least one time"),
    ("youtube", "a", ["24:00"], "publish", "'24:00' is not a time"),
    ("youtube", "a", ["10:60"], "publish", "is not a time"),
    ("youtube", "a", ["10"], "publish", "is not a time"),
    ("youtube", "a", [10], "publish", "is not a time"),
    ("youtube", "a", ["10:00"], "later", "Unknown mode"),
    ("twitter", "a", ["10:00"], "draft", "Drafts only exist for YouTube"),
])
def test_unusable_schedules_are_refused(project, platform, account_id, times, mode, message):
    with pytest.raises(ValueError, match=message):
        schedules.add_schedule(platform, account_id, times, mode)
    assert schedules.list_schedules() == []


def test_schedules_can_be_changed_and_removed(project):
    first = schedules.add_schedule("youtube", "yt-1", ["10:00"])
    second = schedules.add_schedule("twitter", "tw-1", ["10:00"])

    changed = schedules.update_schedule(first["id"], enabled=False, times=["7:00"])
    assert (changed["enabled"], changed["times"]) == (False, ["07:00"])
    assert schedules.list_schedules() == [changed, second]

    with pytest.raises(ValueError, match="Drafts only"):
        schedules.update_schedule(second["id"], mode="draft")
    with pytest.raises(ValueError, match="no editable field 'id'"):
        schedules.update_schedule(second["id"], id="x")

    schedules.remove_schedule(first["id"])
    assert schedules.list_schedules() == [second]
    for action in (schedules.remove_schedule, schedules.update_schedule):
        with pytest.raises(schedules.ScheduleNotFoundError, match="There is no schedule"):
            action(first["id"])


def test_broken_entries_are_ignored_but_not_lost(project, capsys):
    good = {"id": "a", "platform": "youtube", "account_id": "yt-1", "times": ["10:00"]}
    broken = ["text", {"id": "b"}, {**good, "id": "c", "times": ["soon"]}]
    (project / ".mp" / "schedules.json").write_text(json.dumps({"schedules": [good, *broken]}))

    assert [schedule["id"] for schedule in schedules.list_schedules()] == ["a"]
    assert capsys.readouterr().out.count("Ignoring a broken entry") == 3

    schedules.update_schedule("a", enabled=False)
    assert json.loads((project / ".mp" / "schedules.json").read_text())["schedules"][1:] == broken


def test_removing_an_account_removes_its_schedules(project):
    add_youtube_account(project, "yt-1")
    schedules.add_schedule("youtube", "yt-1", ["10:00"])
    kept = schedules.add_schedule("youtube", "yt-2", ["10:00"])

    cache.remove_account("youtube", "yt-1")

    assert schedules.list_schedules() == [kept]


@pytest.mark.parametrize("fields, now, expected", [
    ({}, NOON, NOON.replace(hour=18)),
    ({}, NOON.replace(hour=18), datetime(2026, 3, 11, 10, 0)),
    ({}, NOON.replace(hour=17, minute=59, second=59), NOON.replace(hour=18)),
    ({"enabled": False}, NOON, None),
])
def test_the_next_run(fields, now, expected):
    assert schedules.get_next_run(make(**fields), now) == expected


LONG_AGO = NOON - timedelta(days=30)


@pytest.mark.parametrize("fields, now, since, expected", [
    # Was never run, and the scheduler was open at ten
    ({}, NOON, LONG_AGO, NOON.replace(hour=10)),
    # Not opened before twelve
    ({}, NOON, NOON, None),
    ({"last_run": stored(NOON.replace(hour=10, second=3))}, NOON, LONG_AGO, None),
    ({"last_run": stored(NOON.replace(hour=9, minute=59))}, NOON, LONG_AGO, NOON.replace(hour=10)),
    # Added at noon: ten o'clock is for tomorrow
    ({"changed": stored(NOON)}, NOON, LONG_AGO, None),
    ({"enabled": False}, NOON, LONG_AGO, None),
    # Yesterday evening was missed while the computer was asleep, this is still one run
    ({}, NOON.replace(hour=8), LONG_AGO, NOON.replace(hour=18) - timedelta(days=1)),
    # The clock was wrong during the last run
    ({"last_run": stored(NOON + timedelta(days=400))}, NOON, LONG_AGO, NOON.replace(hour=10)),
    # The hour that is repeated when daylight saving time ends
    ({"last_run": stored(NOON + timedelta(minutes=30))}, NOON, LONG_AGO, None),
    ({"last_run": "yesterday"}, NOON, LONG_AGO, NOON.replace(hour=10)),
])
def test_when_a_schedule_is_due(fields, now, since, expected):
    assert schedules.get_due_time(make(**fields), since, now) == expected
