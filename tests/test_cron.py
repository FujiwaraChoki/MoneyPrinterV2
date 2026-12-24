import json
import os
import shutil
import signal
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer

import pytest

from automation_project import (
    ROOT_DIR,
    SRC_DIR,
    add_twitter_account,
    add_youtube_account,
    use_fake_twitter,
    use_fake_youtube,
    use_folder,
)

import cache
import cron
import drafts
import llm_provider
import pipeline
import schedules


@pytest.fixture
def project(tmp_path, monkeypatch):
    use_folder(monkeypatch, tmp_path)
    add_youtube_account(tmp_path)
    add_twitter_account(tmp_path)
    return tmp_path


@pytest.fixture
def run(project, monkeypatch):
    """Runs cron.py in this process and returns its exit status."""

    def run_cron(*args):
        monkeypatch.setattr(sys, "argv", ["cron.py", *args])
        try:
            cron.main()
        except SystemExit as e:
            return e.code
        return 0

    return run_cron


@pytest.fixture
def youtube(project, monkeypatch):
    return use_fake_youtube(monkeypatch)


@pytest.fixture
def twitter(project, monkeypatch):
    return use_fake_twitter(monkeypatch)


@pytest.fixture
def crossposts(monkeypatch):
    calls = []
    monkeypatch.setattr(
        pipeline, "maybe_crosspost_youtube_short", lambda **arguments: calls.append(arguments)
    )
    return calls


@pytest.mark.parametrize("args, message", [
    ((), "Usage:"),
    (("youtube",), "Usage:"),
    (("facebook", "yt-1", "m"), "Invalid purpose 'facebook'"),
    (("youtube", "", "m"), "cannot be empty"),
    (("youtube", "nope", "m"), "no youtube account with the UUID 'nope'"),
    (("twitter", "yt-1", "m"), "no twitter account with the UUID 'yt-1'"),
    (("schedule", "nope"), "no schedule with the ID 'nope'"),
])
def test_wrong_arguments_are_reported(run, capsys, args, message):
    assert run(*args) == 1
    assert message in capsys.readouterr().out


def test_a_successful_upload_is_cross_posted(run, youtube, crossposts):
    assert run("youtube", "yt-1", "given-model") == 0

    assert llm_provider.get_active_model() == "given-model"
    (draft,) = drafts.list_drafts()
    assert draft["status"] == "published"
    assert crossposts == [{
        "video_path": drafts.draft_file(draft["id"], "video"), "title": youtube.title, "interactive": False,
    }]
    assert youtube.instances[-1].quits == 1


def test_the_configured_model_is_the_default(run, youtube, crossposts):
    assert run("youtube", "yt-1") == 0
    assert llm_provider.get_active_model() == "configured-model"


def test_no_model_at_all_is_reported(project, run, capsys):
    (project / "config.json").write_text("{}")

    assert run("twitter", "tw-1") == 1
    assert "No language model is selected" in capsys.readouterr().out


@pytest.mark.parametrize("result, message", [
    (False, "The upload to YouTube failed"), (RuntimeError("profile in use"), "profile in use"),
])
def test_a_failed_upload_keeps_the_video_and_exits_with_an_error(
    run, youtube, crossposts, capsys, result, message
):
    youtube.upload_result = result

    assert run("youtube", "yt-1", "m") == 1

    (draft,) = drafts.list_drafts()
    printed = capsys.readouterr().out
    assert message in printed
    assert drafts.draft_file(draft["id"], "video") in printed
    assert crossposts == []


def test_a_failed_generation_exits_with_an_error(run, youtube, capsys):
    youtube.generate_error = RuntimeError("Ollama is not running")

    assert run("youtube", "yt-1", "m") == 1

    assert "Ollama is not running" in capsys.readouterr().out
    assert drafts.list_drafts() == []


@pytest.mark.parametrize("failure, status", [(None, 0), (RuntimeError("not logged in"), 1)])
def test_posting_closes_the_browser_and_reports_failures(run, twitter, capsys, failure, status):
    twitter.error = failure

    assert run("twitter", "tw-1", "m") == status

    assert twitter.instances[-1].quits == 1
    assert ("not logged in" in capsys.readouterr().out) == bool(failure)


def test_a_schedule_can_be_run(run, youtube):
    schedule = schedules.add_schedule("youtube", "yt-1", ["10:00"], "draft")

    assert run("schedule", schedule["id"]) == 0

    assert schedules.get_schedule(schedule["id"])["last_status"] == "success"
    assert [draft["status"] for draft in drafts.list_drafts()] == ["draft"]


# --- Real processes, in a copy of the project ---


@pytest.fixture
def copied_project(project):
    shutil.copytree(SRC_DIR, project / "src", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(os.path.join(ROOT_DIR, "scripts"), project / "scripts")
    return project


def test_the_exit_status_reaches_the_shell(copied_project):
    result = subprocess.run(
        [sys.executable, "src/cron.py", "twitter", "nope"],
        cwd=copied_project, capture_output=True, text=True, timeout=60,
    )

    assert result.returncode == 1
    assert "no twitter account with the UUID 'nope'" in result.stdout
    assert "Traceback" not in result.stderr


@pytest.mark.skipif(os.name == "nt", reason="uses POSIX signals")
def test_an_interrupted_job_ends_without_a_traceback(copied_project):
    requested, answered = threading.Event(), threading.Event()

    class SlowOllama(BaseHTTPRequestHandler):
        def do_POST(self):
            requested.set()
            answered.wait(30)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), SlowOllama)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    (copied_project / "config.json").write_text(json.dumps({
        "ollama_base_url": f"http://127.0.0.1:{server.server_port}", "nanobanana2_api_key": "key", "ollama_model": "m",
    }))
    process = subprocess.Popen(
        [sys.executable, "src/cron.py", "youtube", "yt-1", "m"],
        cwd=copied_project, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        assert requested.wait(60)
        process.send_signal(signal.SIGINT)
        output, errors = process.communicate(timeout=20)
    finally:
        process.kill()
        answered.set()
        server.shutdown()
        server.server_close()

    assert process.returncode == 130
    assert "The youtube job was stopped" in output
    assert "Traceback" not in errors


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
class TestUploadScript:
    def run_script(self, project, account_id, *args):
        # Only records how it was called, the real one is tested above.
        (project / "src" / "cron.py").write_text("import sys; print('CALLED', sys.argv[1:]); sys.exit(7)")
        return subprocess.run(
            ["bash", str(project / "scripts" / "upload_video.sh"), *args],
            cwd=project.parent, input=f"{account_id}\n", capture_output=True, text=True, timeout=60,
        )

    @pytest.mark.parametrize("args, expected", [
        ((), ["youtube", "yt-2"]),
        (("my-model",), ["youtube", "yt-2", "my-model"]),
    ])
    def test_one_of_several_accounts_can_be_chosen(self, copied_project, args, expected):
        add_youtube_account(copied_project, "yt-2", nickname="Zweiter Kanal ü")

        result = self.run_script(copied_project, "yt-2", *args)

        assert f"CALLED {expected}" in result.stdout, result.stdout + result.stderr
        assert "yt-2 Zweiter Kanal ü" in result.stdout
        assert result.returncode == 7

    @pytest.mark.parametrize("account_id", ["yt", "yt-1 yt-2", "", "yt.1", "Channel"])
    def test_other_ids_are_refused(self, copied_project, account_id):
        result = self.run_script(copied_project, account_id)

        assert result.returncode == 1
        assert "ID not found" in result.stdout
        assert "CALLED" not in result.stdout

    def test_missing_accounts_are_explained(self, copied_project):
        os.remove(cache.get_youtube_cache_path())

        result = self.run_script(copied_project, "yt-1")

        assert result.returncode == 1
        assert "No YouTube accounts found" in result.stdout
