import json
import os
import shutil
import signal
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import pytest


ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")

if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import cache
import config
import cron
import llm_provider
import output
import utils

YOUTUBE_ACCOUNT = {
    "id": "yt-1",
    "nickname": "Channel",
    "firefox_profile": "/tmp/profile",
    "niche": "finance",
    "language": "English",
    "videos": [],
}
TWITTER_ACCOUNT = {
    "id": "tw-1",
    "nickname": "Bot",
    "firefox_profile": "/tmp/profile",
    "topic": "finance",
    "posts": [],
}


@pytest.fixture
def project(tmp_path, monkeypatch):
    for module in (config, cache, output, utils):
        monkeypatch.setattr(module, "ROOT_DIR", str(tmp_path))
    (tmp_path / "config.json").write_text(json.dumps({"verbose": False, "ollama_model": "configured-model"}))
    cache.add_account("youtube", YOUTUBE_ACCOUNT)
    cache.add_account("twitter", TWITTER_ACCOUNT)
    return tmp_path


@pytest.fixture
def run(monkeypatch):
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
def youtube(project):
    with patch("cron.YouTube", autospec=True) as youtube_cls, patch("cron.TTS", autospec=True):
        instance = youtube_cls.return_value
        instance.youtube_cls = youtube_cls
        instance.metadata = {"title": "Title"}

        def generate_video(tts, topic=None):
            video = project / ".mp" / "generated.mp4"
            video.write_bytes(b"video")
            instance.video_path = str(video)
            return str(video)

        instance.generate_video.side_effect = generate_video
        instance.upload_video.return_value = True
        yield instance


@pytest.fixture
def crosspost():
    with patch("cron.maybe_crosspost_youtube_short", autospec=True) as crosspost_mock:
        yield crosspost_mock


@pytest.mark.parametrize("args, message", [
    ((), "Usage:"),
    (("youtube",), "Usage:"),
    (("facebook", "yt-1", "m"), "Invalid purpose 'facebook'"),
    (("youtube", "", "m"), "cannot be empty"),
    (("youtube", "nope", "m"), "no youtube account with the UUID 'nope'"),
    (("twitter", "yt-1", "m"), "no twitter account with the UUID 'yt-1'"),
])
def test_wrong_arguments_are_reported(project, run, capsys, args, message):
    assert run(*args) == 1
    assert message in capsys.readouterr().out


def test_a_successful_upload_is_cross_posted(run, youtube, crosspost):
    assert run("youtube", "yt-1", "given-model") == 0

    assert llm_provider.get_active_model() == "given-model"
    youtube.youtube_cls.assert_called_once_with(
        "yt-1", "Channel", "/tmp/profile", "finance", "English", channel_id=None
    )
    crosspost.assert_called_once_with(
        video_path=youtube.video_path, title="Title", interactive=False
    )
    youtube.quit.assert_called_once_with()


def test_the_configured_model_is_the_default(run, youtube, crosspost):
    assert run("youtube", "yt-1") == 0
    assert llm_provider.get_active_model() == "configured-model"


def test_no_model_at_all_is_reported(project, run, capsys):
    (project / "config.json").write_text("{}")

    assert run("twitter", "tw-1") == 1
    assert "No Ollama model specified" in capsys.readouterr().out


@pytest.mark.parametrize("outcome, message", [
    ({"return_value": False}, "YouTube upload failed"),
    ({"side_effect": RuntimeError("profile in use")}, "profile in use"),
])
def test_a_failed_upload_keeps_the_video_and_exits_with_an_error(
    project, run, youtube, crosspost, capsys, outcome, message
):
    youtube.upload_video.configure_mock(**outcome)

    assert run("youtube", "yt-1", "m") == 1

    (video,) = (project / "output").iterdir()
    assert video.read_bytes() == b"video"
    printed = capsys.readouterr().out
    assert message in printed
    assert str(video) in printed
    crosspost.assert_not_called()
    youtube.quit.assert_called_once_with()


def test_temporary_files_of_the_job_are_removed(project, run, youtube, crosspost):
    (project / ".mp" / f"{utils.get_temp_file_prefix()}voice.wav").write_bytes(b"x")
    (project / ".mp" / "pid1-voice.wav").write_bytes(b"of another job")

    assert run("youtube", "yt-1", "m") == 0

    names = {path.name for path in (project / ".mp").iterdir()}
    assert "pid1-voice.wav" in names
    assert f"{utils.get_temp_file_prefix()}voice.wav" not in names


def test_a_missing_field_of_the_account_is_named(run, youtube, capsys):
    cache.update_account("youtube", "yt-1", lambda account: account.pop("niche"))

    assert run("youtube", "yt-1", "m") == 1
    assert "'Channel' has no niche" in capsys.readouterr().out


def test_a_failed_generation_exits_with_an_error(run, youtube, crosspost, capsys):
    youtube.generate_video.side_effect = RuntimeError("Ollama is not running")

    assert run("youtube", "yt-1", "m") == 1

    assert "Ollama is not running" in capsys.readouterr().out
    youtube.upload_video.assert_not_called()


@pytest.mark.parametrize("failure, status", [(None, 0), (RuntimeError("not logged in"), 1)])
def test_posting_closes_the_browser_and_reports_failures(project, run, capsys, failure, status):
    with patch("cron.Twitter", autospec=True) as twitter_cls:
        twitter_cls.return_value.post.side_effect = failure

        assert run("twitter", "tw-1", "m") == status

    twitter_cls.return_value.quit.assert_called_once_with()
    assert ("not logged in" in capsys.readouterr().out) == bool(failure)


# --- Real processes, in a copy of the project ---


@pytest.fixture
def copied_project(project):
    shutil.copytree(SRC_DIR, project / "src")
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
        "ollama_base_url": f"http://127.0.0.1:{server.server_port}", "nanobanana2_api_key": "key",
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
        cache.add_account("youtube", {**YOUTUBE_ACCOUNT, "id": "yt-2", "nickname": "Zweiter Kanal ü"})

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
        os.remove(copied_project / ".mp" / "youtube.json")

        result = self.run_script(copied_project, "yt-1")

        assert result.returncode == 1
        assert "No YouTube accounts found" in result.stdout
