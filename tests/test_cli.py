import contextlib
import http.server
import json
import os
import re
import signal
import shutil
import subprocess
import sys
import threading
import time

import pytest

from automation_project import (
    ROOT_DIR,
    add_twitter_account,
    add_youtube_account,
    use_fake_twitter,
    use_fake_youtube,
    use_folder,
)

import cache
import cli
import contacts
import drafts
import llm_provider
import scheduler
import schedules

CHANNEL_ID = "UC" + "a1_-" * 5 + "zz"


@pytest.fixture
def project(tmp_path, monkeypatch):
    use_folder(monkeypatch, tmp_path)
    monkeypatch.setattr(cli, "ROOT_DIR", str(tmp_path))
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("a command asked a question"))
    return tmp_path


@pytest.fixture
def run(project, capsys):
    """Runs a command with --json. Returns the exit code and what it printed."""

    def run_command(*arguments):
        capsys.readouterr()
        exit_code = cli.main([*arguments, "--json"])
        return exit_code, json.loads(capsys.readouterr().out)

    return run_command


@pytest.fixture
def youtube(project, monkeypatch):
    add_youtube_account(project)
    return use_fake_youtube(monkeypatch)


@pytest.fixture
def twitter(project, monkeypatch):
    add_twitter_account(project)
    return use_fake_twitter(monkeypatch)


@contextlib.contextmanager
def somebody_working():
    """Another thread holds the work lock meanwhile, like another process would."""
    started, done = threading.Event(), threading.Event()

    def work():
        with scheduler.exclusive_work():
            started.set()
            done.wait(10)

    thread = threading.Thread(target=work)
    thread.start()
    assert started.wait(5)
    try:
        yield
    finally:
        done.set()
        thread.join(5)


# --- Accounts ---


def test_the_life_of_an_account(run, project):
    code, account = run(
        "accounts", "add", "--platform", "youtube", "--nickname", "Kanal ü", "--niche", "space",
        "--channel-id", f"https://studio.youtube.com/channel/{CHANNEL_ID}/videos", "--persona", "dry",
    )
    assert code == 0
    assert account["firefox_profile"] == str(project / "profile")
    assert (account["language"], account["channel_id"], account["persona"]) == ("English", CHANNEL_ID, "dry")

    code, changed = run("accounts", "edit", account["id"], "--persona", "", "--niche", "cats")
    assert code == 0
    assert changed["niche"] == "cats"
    assert "persona" not in changed

    cache.update_account("youtube", account["id"], lambda stored: stored["videos"].append({"title": "x"}))
    code, listed = run("accounts", "list")
    assert [(entry["id"], entry["platform"], entry["published"]) for entry in listed] == [
        (account["id"], "youtube", 1)
    ]
    assert run("accounts", "list", "--platform", "twitter") == (0, [])

    assert run("accounts", "remove", account["id"]) == (0, {"id": account["id"], "removed": True})
    assert run("accounts", "list") == (0, [])


@pytest.mark.parametrize("arguments, code, message", [
    (("add", "--platform", "youtube", "--nickname", "x"), 2, "niche cannot be empty"),
    (("add", "--platform", "twitter", "--nickname", "x", "--topic", "y", "--niche", "z"), 2, "has no niche"),
    (("add", "--platform", "twitter", "--nickname", "x", "--topic", "y", "--firefox-profile", "/nope"), 2,
     "no Firefox profile folder at '/nope'"),
    (("edit", "yt-1", "--channel-id", "@handle"), 2, "not a channel ID"),
    (("edit", "yt-1"), 2, "Nothing to change"),
    (("edit", "nope", "--niche", "x"), 3, "no account with the UUID 'nope'"),
    (("remove", "nope"), 3, "no account"),
])
def test_mistakes_with_accounts_change_nothing(run, project, arguments, code, message):
    add_youtube_account(project)
    before = cache.get_accounts("youtube")

    exit_code, result = run("accounts", *arguments)

    assert exit_code == code
    assert message in result["error"]
    assert cache.get_accounts("youtube") == before
    assert cache.get_accounts("twitter") == []


# --- Shorts and drafts ---


def test_a_short_is_only_published_with_the_flag(run, youtube):
    code, draft = run("short", "create", "--account", "yt-1", "--topic", "Bonds")
    assert code == 0
    assert (draft["topic"], draft["status"]) == ("Bonds", "draft")
    assert os.path.isfile(draft["video_path"])
    assert youtube.instances[-1].visibility == "not uploaded"

    code, published = run("short", "create", "--account", "yt-1", "--publish", "--visibility", "private")
    assert (code, published["status"]) == (0, "published")
    assert youtube.instances[-1].visibility == "private"


def test_a_failed_upload_names_the_draft(run, youtube):
    youtube.upload_result = False

    code, result = run("short", "create", "--account", "yt-1", "--publish")

    (draft,) = drafts.list_drafts()
    assert code == 1
    assert f"The draft {draft['id']} was not published" in result["error"]


@pytest.mark.parametrize("arguments, code, message", [
    (("--account", "nope"), 3, "no account"),
    (("--account", "tw-1"), 1, "is a twitter account"),
    (("--account", "yt-1", "--visibility", "public"), 2, "together with --publish"),
])
def test_a_short_needs_a_youtube_account(run, youtube, twitter, arguments, code, message):
    exit_code, result = run("short", "create", *arguments)
    assert exit_code == code
    assert message in result["error"]
    assert youtube.instances == []


def test_no_model_is_reported_before_anything_starts(run, youtube, project):
    (project / "config.json").write_text("{}")
    code, result = run("short", "create", "--account", "yt-1")
    assert code == 1
    assert "No language model is selected" in result["error"]
    assert youtube.instances == []


def test_the_only_model_of_ollama_is_used(run, youtube, project, monkeypatch):
    (project / "config.json").write_text("{}")
    monkeypatch.setattr(llm_provider, "_list_ollama_models", lambda: ["one:1b"])
    assert run("short", "create", "--account", "yt-1")[0] == 0


def test_drafts_can_be_reviewed_edited_published_and_deleted(run, youtube):
    draft_id = run("short", "create", "--account", "yt-1")[1]["id"]

    assert run("drafts", "show", draft_id)[1]["script"] == "Buy the whole market."
    code, draft = run("drafts", "edit", draft_id, "--title", "New", "--tags", "a, b,a")
    assert (code, draft["title"], draft["tags"]) == (0, "New", ["a", "b"])
    assert run("drafts", "edit", draft_id, "--title", "x" * 200)[0] == 2
    assert run("drafts", "publish", draft_id)[1]["status"] == "published"
    code, result = run("drafts", "publish", draft_id)
    assert (code, "already online" in result["error"]) == (1, True)
    assert len(run("drafts", "list", "--status", "published")[1]) == 1
    assert run("drafts", "list", "--status", "draft") == (0, [])
    assert run("drafts", "delete", draft_id) == (0, {"id": draft_id, "deleted": True})
    for action in ("show", "publish", "delete"):
        assert run("drafts", action, draft_id)[0] == 3


def test_a_crashed_upload_is_not_repeated_without_a_warning(run, youtube):
    draft_id = run("short", "create", "--account", "yt-1")[1]["id"]
    drafts.update_draft(draft_id, status="publishing")

    code, result = run("drafts", "publish", draft_id)

    assert (code, "check YouTube Studio before you publish it again" in result["error"]) == (1, True)
    assert [instance.visibility for instance in youtube.instances] == ["not uploaded"]
    assert run("drafts", "publish", draft_id)[1]["status"] == "published"


@pytest.mark.parametrize("action", ["show", "edit", "delete"])
def test_a_crashed_upload_does_not_lock_the_draft(run, youtube, action):
    draft_id = run("short", "create", "--account", "yt-1")[1]["id"]
    drafts.update_draft(draft_id, status="publishing")

    code, result = run("drafts", action, draft_id, *(["--title", "New"] if action == "edit" else []))

    assert code == 0, result
    assert run("drafts", "list")[1] == [] or run("drafts", "list")[1][0]["status"] == "failed"


def test_a_change_that_would_not_reach_youtube_is_refused(run, youtube):
    draft_id = run("short", "create", "--account", "yt-1")[1]["id"]
    drafts.update_draft(draft_id, status="publishing")
    # Somebody else really is publishing it
    with somebody_working():
        code, result = run("drafts", "edit", draft_id, "--title", "New")
        assert (code, result["error"]) == (1, drafts.PUBLISHING_MESSAGE)

    drafts.update_draft(draft_id, status="published")
    code, result = run("drafts", "edit", draft_id, "--title", "New")
    assert (code, "already on YouTube" in result["error"]) == (1, True)
    assert drafts.get_draft(draft_id)["title"] == youtube.title


def test_only_publishing_needs_a_firefox_profile(run, youtube, project):
    (project / "config.json").write_text(json.dumps({"ollama_model": "m"}))
    code, account = run("accounts", "add", "--platform", "youtube", "--nickname", "Space", "--niche", "space facts")
    assert (code, "firefox_profile" in account) == (0, False)

    code, draft = run("short", "create", "--account", account["id"])
    assert (code, draft["status"]) == (0, "draft")

    for arguments in (
        ("short", "create", "--account", account["id"], "--publish"),
        ("schedule", "add", "--account", account["id"], "--times", "10:00"),
    ):
        code, result = run(*arguments)
        assert (code, "Firefox profile of 'Space' is missing" in result["error"]) == (2, True)
    assert len(drafts.list_drafts()) == 1
    assert run("schedule", "add", "--account", account["id"], "--times", "10:00", "--mode", "draft")[0] == 0
    assert run("drafts", "publish", draft["id"])[0] == 1
    assert drafts.get_draft(draft["id"])["status"] == "draft"

    assert run("accounts", "edit", account["id"], "--firefox-profile", str(project / "profile"))[0] == 0
    assert run("drafts", "publish", draft["id"])[1]["status"] == "published"


# --- Tweets ---


def test_a_tweet_is_only_published_with_the_flag(run, twitter):
    code, tweet = run("tweet", "create", "--account", "tw-1")
    assert (code, tweet["text"], tweet["published"]) == (0, twitter.text, False)
    assert twitter.posted == []

    assert run("tweet", "create", "--account", "tw-1", "--publish")[1]["published"] is True
    assert run("tweet", "publish", "--account", "tw-1", "--text", "Mine")[0] == 0
    assert twitter.posted == [twitter.text, "Mine"]
    assert run("tweet", "publish", "--account", "tw-1", "--text", "x" * 281)[0] == 1


# --- Schedules ---


def test_the_life_of_a_schedule(run, youtube, capsys):
    code, schedule = run("schedule", "add", "--account", "yt-1", "--times", "18:00, 9:00", "--mode", "draft")
    assert (code, schedule["platform"], schedule["times"]) == (0, "youtube", ["09:00", "18:00"])
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT(09|18):00", schedule["next_run"])

    assert cli.main(["schedule", "list"]) == 0
    assert "None of them is right now" in capsys.readouterr().out

    code, changed = run("schedule", "edit", schedule["id"], "--disable")
    assert (changed["enabled"], changed["next_run"]) == (False, None)

    code, result = run("schedule", "run", schedule["id"])
    assert (code, "Created the draft" in result["summary"]) == (0, True)
    assert len(drafts.list_drafts()) == 1

    assert run("schedule", "remove", schedule["id"])[0] == 0
    for action in ("remove", "run"):
        assert run("schedule", action, schedule["id"])[0] == 3
    assert run("schedule", "list") == (0, [])


@pytest.mark.parametrize("arguments, code", [
    (("--account", "yt-1", "--times", "25:00"), 2),
    (("--account", "tw-1", "--times", "10:00", "--mode", "draft"), 2),
    (("--account", "nope", "--times", "10:00"), 3),
])
def test_unusable_schedules_are_refused(run, youtube, twitter, arguments, code):
    assert run("schedule", "add", *arguments)[0] == code
    assert schedules.list_schedules() == []


# --- The rest ---


def test_opt_outs_can_be_added(run):
    assert run("outreach", "opt-out", "Info@Hotel.ch") == (0, {"email": "info@hotel.ch", "added": True})
    assert run("outreach", "opt-out", "nonsense")[0] == 2
    contacts.add_contacted("a@b.ch", "A")
    code, listed = run("outreach", "contacts")
    assert [entry["email"] for entry in listed["contacted"]] == ["a@b.ch"]
    assert [entry["email"] for entry in listed["opt_outs"]] == ["info@hotel.ch"]


def test_the_dashboard_gets_its_options(project, monkeypatch):
    import web

    calls = []
    monkeypatch.setattr(web, "run_dashboard", lambda **options: calls.append(options))

    assert cli.main(["dashboard"]) == 0
    assert cli.main(["dashboard", "--host", "0.0.0.0", "--port", "9000", "--no-browser"]) == 0

    assert calls == [
        {"host": "127.0.0.1", "port": 8765, "open_browser": True},
        {"host": "0.0.0.0", "port": 9000, "open_browser": False},
    ]


@pytest.mark.parametrize("status, ready", [(0, True), (1, False)])
def test_doctor_reports_every_check(run, project, status, ready):
    (project / "scripts").mkdir()
    (project / "scripts" / "preflight_local.py").write_text(
        f"import sys; print('[OK] Python'); print('       hint'); print('[FAIL] Ollama ü'); sys.exit({status})",
        encoding="utf-8",
    )

    code, result = run("doctor")

    assert (code, result["ready"]) == (0 if ready else 1, ready)
    assert result["checks"] == [
        {"level": "ok", "message": "Python"}, {"level": "failed", "message": "Ollama ü"}
    ]


@pytest.mark.parametrize("arguments", [[], ["accounts"], ["short", "create"], ["schedule", "add"], ["nope"]])
def test_missing_arguments_exit_with_two(project, arguments, capsys):
    with pytest.raises(SystemExit) as ended:
        cli.main(arguments)
    assert ended.value.code == 2
    assert "usage:" in capsys.readouterr().err


def test_a_missing_config_is_explained(run, project):
    os.remove(project / "config.json")
    code, result = run("schedule", "run")
    assert code == 1
    assert "config.example.json" in result["error"]


# --- The real program ---


@pytest.fixture
def copy(project):
    shutil.copytree(os.path.join(ROOT_DIR, "src"), project / "src", ignore=shutil.ignore_patterns("__pycache__"))
    return project


def test_json_is_the_only_output_of_the_program(copy):
    add_youtube_account(copy, nickname="Kanal ü")
    result = subprocess.run(
        [sys.executable, "src/cli.py", "schedule", "add", "--account", "yt-1", "--times", "10:00", "--json"],
        cwd=copy, capture_output=True, encoding="utf-8", timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["account_id"] == "yt-1"
    assert "Added the schedule" in result.stderr


@pytest.mark.skipif(os.name == "nt", reason="uses POSIX signals")
def test_a_job_does_not_print_between_the_json(copy):
    add_twitter_account(copy)
    (copy / "src" / "cron.py").write_text("print('a job ran', flush=True)")
    schedule = schedules.add_schedule("twitter", "tw-1", [time.strftime("%H:%M")])
    with cache.editing_entries(cache.get_schedules_cache_path(), "schedules") as entries:
        entries[0]["changed"] = None

    process = subprocess.Popen(
        [sys.executable, "src/cli.py", "schedule", "run", "--json"],
        cwd=copy, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        deadline = time.monotonic() + 10
        while schedules.get_schedule(schedule["id"])["last_status"] != "success":
            assert time.monotonic() < deadline
            time.sleep(0.05)
        process.send_signal(signal.SIGINT)
        output, errors = process.communicate(timeout=10)
    finally:
        process.kill()

    assert json.loads(output) == {"stopped": True}
    assert "a job ran" in errors


@pytest.mark.skipif(os.name == "nt", reason="uses POSIX signals")
def test_the_runner_starts_a_due_job_and_stops_it_with_ctrl_c(copy):
    """The whole chain: cli.py, the scheduler, cron.py and the pipeline, up to a slow model."""
    requested, answered = threading.Event(), threading.Event()

    class SlowOllama(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            requested.set()
            answered.wait(30)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), SlowOllama)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    (copy / "config.json").write_text(json.dumps({
        "ollama_model": "m", "ollama_base_url": f"http://127.0.0.1:{server.server_port}",
    }))
    add_twitter_account(copy)
    schedule = schedules.add_schedule("twitter", "tw-1", [time.strftime("%H:%M")])
    with cache.editing_entries(cache.get_schedules_cache_path(), "schedules") as entries:
        entries[0]["changed"] = None

    process = subprocess.Popen(
        [sys.executable, "src/cli.py", "schedule", "run"],
        cwd=copy, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        assert requested.wait(30)
        assert schedules.get_schedule(schedule["id"])["last_status"] == "running"
        assert scheduler.is_work_running()
        assert scheduler.is_runner_open()
        process.send_signal(signal.SIGINT)
        time.sleep(0.5)
        # It waits for the job, unless Ctrl+C is pressed again
        assert process.poll() is None
        process.send_signal(signal.SIGINT)
        output, errors = process.communicate(timeout=25)
    finally:
        process.kill()
        answered.set()
        server.shutdown()
        server.server_close()

    assert process.returncode == 0, output + errors
    assert "Traceback" not in errors
    assert schedules.get_schedule(schedule["id"])["last_status"] == "failed: the job was stopped"
    assert not scheduler.is_work_running()
    assert not scheduler.is_runner_open()
