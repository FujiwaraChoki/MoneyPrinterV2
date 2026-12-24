import json
import os
import re
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import pytest
import schedule


ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")

if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import cache
import config
import llm_provider
import main
import output
import scheduler
import utils

YOUTUBE_MENU, TWITTER_MENU, AFFILIATE_MENU, OUTREACH_MENU, QUIT = "1", "2", "3", "4", "5"
CHANNEL_ID = "UC" + "a1_-" * 5 + "zz"


@pytest.fixture
def project(tmp_path, monkeypatch):
    """An empty project folder with its own config, caches and output."""
    (tmp_path / ".mp").mkdir()
    (tmp_path / "profile").mkdir()
    (tmp_path / "config.json").write_text(json.dumps({"ollama_model": "test-model"}))

    for module in (config, cache, utils, output, scheduler):
        monkeypatch.setattr(module, "ROOT_DIR", str(tmp_path))

    monkeypatch.setattr(main, "_tts", None)
    monkeypatch.setattr(scheduler, "_work_lock", threading.RLock())
    # The background thread has its own tests.
    monkeypatch.setattr(scheduler, "start", lambda: None)
    schedule.clear()
    yield tmp_path
    schedule.clear()


@pytest.fixture
def answer(monkeypatch):
    """Scripts the user's answers. Asking for more answers than given fails the test."""

    def script(*answers):
        remaining = list(answers)

        def fake_input(prompt=""):
            print(prompt)
            assert remaining, f"Unexpected question: {prompt}"
            return remaining.pop(0)

        monkeypatch.setattr("builtins.input", fake_input)
        return remaining

    return script


def add_youtube_account(project, account_id="yt-1", **extra):
    cache.add_account("youtube", {
        "id": account_id,
        "nickname": f"Channel {account_id}",
        "firefox_profile": str(project / "profile"),
        "niche": "finance",
        "language": "English",
        "videos": [],
        **extra,
    })


def add_twitter_account(project, account_id="tw-1"):
    cache.add_account("twitter", {
        "id": account_id,
        "nickname": f"Bot {account_id}",
        "firefox_profile": str(project / "profile"),
        "topic": "finance",
        "posts": [],
    })


@pytest.fixture
def youtube(project):
    """Replaces the video pipeline by one that writes a small file into `.mp`."""
    with patch("main.YouTube", autospec=True) as youtube_cls, patch("main.TTS", autospec=True) as tts_cls:
        instance = youtube_cls.return_value
        instance.metadata = {"title": "Why ETFs? #money"}
        instance.youtube_cls = youtube_cls
        instance.tts_cls = tts_cls

        def generate_video(tts, topic=None):
            path = project / ".mp" / "generated.mp4"
            path.write_bytes(b"video")
            return str(path)

        instance.generate_video.side_effect = generate_video
        instance.upload_video.return_value = True
        yield instance


# --- Input handling (#223) ---


def test_thousands_of_wrong_inputs_do_not_end_the_menu(project, answer):
    remaining = answer(*["abc", "", "0", "-1", "99", "²"] * 500, QUIT)

    main.main_menu()

    assert remaining == []


def test_letters_in_the_account_menus_do_not_crash(project, answer, youtube):
    add_youtube_account(project)
    remaining = answer(
        YOUTUBE_MENU, "1",
        "upload", "4", "often", "4",  # wrong option, CRON menu, wrong frequency, Quit
        "5", QUIT,
    )

    main.main_menu()

    assert remaining == []
    assert schedule.get_jobs() == []


def test_unknown_account_number_returns_to_the_main_menu(project, answer, capsys):
    add_youtube_account(project)
    remaining = answer(YOUTUBE_MENU, "7", YOUTUBE_MENU, "x", QUIT)

    main.main_menu()

    assert remaining == []
    assert capsys.readouterr().out.count("Invalid account selected") == 2


@pytest.mark.parametrize("text, expected", [
    ("yes", True), ("Y", True), (" Yes ", True), ("no", False), ("", False), ("yep", False),
])
def test_ask_yes_no(answer, text, expected):
    answer(text)

    assert main.ask_yes_no("Sure?") is expected


# --- Accounts (#83) ---


def test_another_youtube_account_with_a_channel_id_can_be_added(project, answer):
    add_youtube_account(project)
    answer(
        YOUTUBE_MENU, "n", "Second channel", str(project / "profile"),
        f"https://studio.youtube.com/channel/{CHANNEL_ID}/videos", "space", "German", QUIT,
    )

    main.main_menu()

    first, second = cache.get_accounts("youtube")
    assert first["id"] == "yt-1"
    assert second["nickname"] == "Second channel"
    assert second["channel_id"] == CHANNEL_ID
    assert second["language"] == "German"
    assert second["videos"] == []


def test_the_channel_id_is_optional_and_checked(project, answer):
    answer(
        YOUTUBE_MENU, "y", "Main", str(project / "profile"),
        "@myhandle", "", "space", "German", QUIT,
    )

    main.main_menu()

    (account,) = cache.get_accounts("youtube")
    assert "channel_id" not in account


@pytest.mark.parametrize("extra, expected", [({}, None), ({"channel_id": CHANNEL_ID}, CHANNEL_ID)])
def test_the_channel_id_reaches_the_automation(project, answer, youtube, extra, expected):
    add_youtube_account(project, **extra)
    answer(YOUTUBE_MENU, "1", "5", QUIT)

    main.main_menu()

    youtube.youtube_cls.assert_called_once_with(
        "yt-1", "Channel yt-1", str(project / "profile"), "finance", "English", channel_id=expected
    )


def test_another_twitter_account_can_be_added(project, answer):
    add_twitter_account(project)
    answer(TWITTER_MENU, "N", "Second", str(project / "profile"), "cats", QUIT)

    main.main_menu()

    assert [account["topic"] for account in cache.get_accounts("twitter")] == ["finance", "cats"]


def test_an_account_with_a_missing_firefox_profile_is_not_saved(project, answer, capsys):
    answer(TWITTER_MENU, "yes", "Bot", str(project / "nope"), QUIT)

    main.main_menu()

    assert cache.get_accounts("twitter") == []
    assert "no Firefox profile folder" in capsys.readouterr().out


def test_the_configured_firefox_profile_is_the_default(project, answer):
    (project / "config.json").write_text(json.dumps({"firefox_profile": str(project / "profile")}))
    answer(TWITTER_MENU, "yes", "Bot", "", "cats", QUIT)

    main.main_menu()

    assert cache.get_accounts("twitter")[0]["firefox_profile"] == str(project / "profile")


def test_an_account_of_the_first_versions_has_a_language(project, answer, youtube):
    # They did not ask for one, and choosing such an account ended the app
    add_youtube_account(project)
    cache.update_account("youtube", "yt-1", lambda account: account.pop("language"))
    remaining = answer(YOUTUBE_MENU, "1", "5", QUIT)

    main.main_menu()

    assert remaining == []
    assert youtube.youtube_cls.call_args.args[4] == "English"


@pytest.mark.parametrize("menu, provider, account, message", [
    (YOUTUBE_MENU, "youtube", {"id": "a", "firefox_profile": "/p"}, "'a' has no niche"),
    (TWITTER_MENU, "twitter", {"nickname": "Bot"}, "'Bot' has no id and no firefox_profile and no topic"),
    (TWITTER_MENU, "twitter", "text", "Twitter Bot stopped: "),
])
def test_an_incomplete_account_does_not_end_the_app(
    project, answer, capsys, menu, provider, account, message
):
    # Issue 83 told users to write accounts into the file by hand
    cache.add_account(provider, account)
    remaining = answer(menu, "1", QUIT) if isinstance(account, dict) else answer(menu, QUIT)

    main.main_menu()

    assert remaining == []
    assert message in capsys.readouterr().out


def test_deleting_an_account_cancels_only_its_jobs(project, answer):
    add_twitter_account(project, "tw-1")
    add_twitter_account(project, "tw-2")
    for account in cache.get_accounts("twitter"):
        scheduler.schedule_account("twitter", account, ["10:00", "16:00"], None)
    answer(TWITTER_MENU, "d", "1", "y", QUIT)

    main.main_menu()

    assert [account["id"] for account in cache.get_accounts("twitter")] == ["tw-2"]
    assert [job.tags for job in schedule.get_jobs()] == [{"tw-2"}, {"tw-2"}]


# --- Creating a Short (#221) ---


def test_a_declined_video_is_kept(project, answer, youtube, capsys):
    add_youtube_account(project)
    (project / ".mp" / "old.png").write_bytes(b"leftover")
    os.utime(project / ".mp" / "old.png", (0, 0))
    # A second video in the same session must not remove the first one either.
    answer(YOUTUBE_MENU, "1", "1", "no", "1", "no", "5", QUIT)

    main.main_menu()

    videos = sorted((project / "output").iterdir())
    assert [video.read_bytes() for video in videos] == [b"video", b"video"]
    assert all(re.search(r"_Why-ETFs-money(-2)?\.mp4$", video.name) for video in videos)
    assert not (project / ".mp" / "old.png").exists()
    youtube.upload_video.assert_not_called()
    assert str(videos[0]) in capsys.readouterr().out


def test_the_user_is_told_that_generating_takes_a_while(project, answer, youtube, capsys):
    add_youtube_account(project)
    printed_before = []
    generate_video = youtube.generate_video.side_effect

    def record_and_generate(tts, topic=None):
        printed_before.append(capsys.readouterr().out)
        return generate_video(tts, topic)

    youtube.generate_video.side_effect = record_and_generate
    answer(YOUTUBE_MENU, "1", "1", "no", "5", QUIT)

    main.main_menu()

    assert "can take several minutes" in printed_before[0]


def test_text_to_speech_is_loaded_once_and_only_for_videos(project, answer, youtube):
    add_youtube_account(project)
    youtube.get_videos.return_value = []

    answer(YOUTUBE_MENU, "1", "3", "5", QUIT)
    main.main_menu()
    youtube.tts_cls.assert_not_called()

    answer(YOUTUBE_MENU, "1", "1", "no", "2", "My topic", "no", "5", QUIT)
    main.main_menu()
    youtube.tts_cls.assert_called_once_with()
    assert [call.kwargs["topic"] for call in youtube.generate_video.call_args_list] == [None, "My topic"]


def test_an_accepted_video_is_uploaded_from_the_output_folder(project, answer, youtube):
    add_youtube_account(project)
    uploaded = []

    def upload_video():
        uploaded.append(youtube.video_path)
        return os.path.isfile(youtube.video_path)

    youtube.upload_video.side_effect = upload_video
    answer(YOUTUBE_MENU, "1", "1", "y", "5", QUIT)

    with patch("main.maybe_crosspost_youtube_short", autospec=True) as crosspost:
        main.main_menu()

    assert os.path.dirname(uploaded[0]) == str(project / "output")
    crosspost.assert_called_once_with(
        video_path=uploaded[0], title="Why ETFs? #money", interactive=True
    )
    youtube.quit.assert_called_once_with()


@pytest.mark.parametrize("outcome", [{"return_value": False}, {"side_effect": RuntimeError("no Firefox")}])
def test_a_failed_upload_keeps_the_video_and_closes_the_browser(project, answer, youtube, outcome):
    add_youtube_account(project)
    youtube.upload_video.configure_mock(**outcome)
    remaining = answer(YOUTUBE_MENU, "1", "1", "yes", "5", QUIT)

    with patch("main.maybe_crosspost_youtube_short", autospec=True) as crosspost:
        main.main_menu()

    assert remaining == []
    assert len(list((project / "output").iterdir())) == 1
    crosspost.assert_not_called()
    youtube.quit.assert_called_once_with()


@pytest.mark.parametrize("failure, message", [
    (RuntimeError("Ollama is not running"), "Creating the Short failed: Ollama is not running"),
    (KeyboardInterrupt(), "Creating the Short was cancelled"),
])
def test_a_failed_generation_leads_back_to_the_menu(project, answer, youtube, capsys, failure, message):
    add_youtube_account(project)
    youtube.generate_video.side_effect = failure
    remaining = answer(YOUTUBE_MENU, "1", "1", "5", QUIT)

    main.main_menu()

    assert remaining == []
    assert message in capsys.readouterr().out
    # Otherwise every scheduled job would wait forever.
    with ThreadPoolExecutor() as other_thread:
        assert other_thread.submit(scheduler._work_lock.acquire, blocking=False).result()


def test_identical_videos_get_their_own_numbers(project, youtube, capsys):
    video = {"date": "2026-01-01", "title": "Same"}
    youtube.get_videos.return_value = [video, dict(video), {"date": "2026-01-02", "title": "x" * 61}]

    main.show_videos(youtube)

    printed = capsys.readouterr().out
    assert re.findall(r"^\|\s+(\d+)", printed, re.MULTILINE) == ["1", "2", "3"]
    assert "Same..." not in printed
    assert "x" * 60 + "..." in printed


# --- Scheduling ---


@pytest.mark.parametrize("choice, times", [
    ("1", [None]),
    ("2", ["10:00", "16:00"]),
    ("3", ["08:00", "12:00", "18:00"]),
])
@pytest.mark.parametrize("platform", ["youtube", "twitter"])
def test_every_frequency_schedules_jobs(project, answer, youtube, capsys, platform, choice, times):
    llm_provider.select_model("test-model")
    if platform == "youtube":
        account_id = "yt-1"
        add_youtube_account(project, account_id)
        answer(YOUTUBE_MENU, "1", "4", choice, "5", QUIT)
    else:
        account_id = "tw-1"
        add_twitter_account(project, account_id)
        answer(TWITTER_MENU, "1", "3", choice, "4", QUIT)

    main.main_menu()

    jobs = schedule.get_jobs()
    assert [job.at_time and job.at_time.strftime("%H:%M") for job in jobs] == times
    assert all((job.interval, job.unit) == (1, "days") for job in jobs)
    command = jobs[0].job_func.args[1]
    assert command == [
        sys.executable, str(project / "src" / "cron.py"), platform, account_id, "test-model",
    ]
    assert "only run while this app is open" in capsys.readouterr().out


def test_setting_up_a_job_again_replaces_it(project, answer, youtube):
    add_youtube_account(project)
    answer(YOUTUBE_MENU, "1", "4", "3", "4", "2", "5", QUIT)

    main.main_menu()

    assert len(schedule.get_jobs()) == 2


# --- Affiliate marketing (#223) ---


def test_a_product_needs_an_existing_twitter_account(project, answer, capsys):
    answer(AFFILIATE_MENU, "yes", "https://example.com/product", "unknown-uuid", QUIT)

    main.main_menu()

    assert cache.get_products() == []
    assert "no Twitter account with the UUID 'unknown-uuid'" in capsys.readouterr().out


def test_an_invalid_affiliate_link_is_not_saved(project, answer):
    add_twitter_account(project)
    answer(AFFILIATE_MENU, "yes", "notalink", "http://[", "https://example.com/1", "tw-1",
           AFFILIATE_MENU, "n", "example.com", "", QUIT)

    with patch("main.AffiliateMarketing", autospec=True):
        main.main_menu()

    assert [product["affiliate_link"] for product in cache.get_products()] == ["https://example.com/1"]


def test_a_product_of_a_deleted_twitter_account_is_reported(project, answer, capsys):
    cache.add_product({"id": "p-1", "affiliate_link": "https://example.com", "twitter_uuid": "gone"})
    remaining = answer(AFFILIATE_MENU, "1", QUIT)

    main.main_menu()

    assert remaining == []
    assert "no longer exists" in capsys.readouterr().out


@pytest.mark.parametrize("failure", [None, RuntimeError("not logged in")])
def test_promoting_a_new_product_closes_the_browser(project, answer, failure):
    add_twitter_account(project)
    cache.add_product({"id": "p-1", "affiliate_link": "https://example.com/1", "twitter_uuid": "tw-1"})
    answer(AFFILIATE_MENU, "n", "https://example.com/2", "tw-1", QUIT)

    with patch("main.AffiliateMarketing", autospec=True) as afm_cls:
        afm_cls.return_value.share_pitch.side_effect = failure
        main.main_menu()

    afm_cls.assert_called_once_with(
        "https://example.com/2", str(project / "profile"), "tw-1", "Bot tw-1", "finance"
    )
    afm_cls.return_value.share_pitch.assert_called_once_with("twitter")
    afm_cls.return_value.quit.assert_called()
    assert len(cache.get_products()) == 2


def test_posting_closes_the_browser_even_if_it_fails(project, answer, capsys):
    add_twitter_account(project)
    remaining = answer(TWITTER_MENU, "1", "1", "4", QUIT)

    with patch("main.Twitter", autospec=True) as twitter_cls:
        twitter_cls.return_value.post.side_effect = RuntimeError("not logged in")
        main.main_menu()

    assert remaining == []
    twitter_cls.return_value.quit.assert_called_once_with()
    assert "Posting to Twitter failed: not logged in" in capsys.readouterr().out


def test_a_failing_outreach_leads_back_to_the_menu(project, answer, capsys):
    remaining = answer(OUTREACH_MENU, QUIT)

    with patch("main.Outreach", autospec=True) as outreach_cls:
        outreach_cls.return_value.start.side_effect = RuntimeError("Go is not installed")
        main.main_menu()

    assert remaining == []
    assert "Outreach failed: Go is not installed" in capsys.readouterr().out


# --- The real app, with a local stand-in for Ollama ---


class FakeOllama(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"models": [{"model": "model-b"}, {"model": "model-a"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def run_app(project, answers):
    """Runs a copy of the app, as a user would."""
    for name in ("src", "assets"):
        shutil.copytree(os.path.join(ROOT_DIR, name), project / name)

    return subprocess.run(
        [sys.executable, "src/main.py"],
        cwd=project,
        input="".join(f"{answer}\n" for answer in answers),
        capture_output=True, text=True, timeout=60,
    )


def test_the_app_starts_asks_for_a_model_and_quits(tmp_path):
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    (tmp_path / "config.json").write_text(json.dumps({
        "ollama_base_url": f"http://127.0.0.1:{server.server_port}",
    }))

    try:
        result = run_app(tmp_path, ["model-a", "9", "1", "letters", QUIT])
    finally:
        server.shutdown()

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Using model: model-a" in result.stdout
    assert "Traceback" not in result.stderr


def test_the_app_ends_cleanly_when_the_input_closes(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({"ollama_model": "test-model"}))

    result = run_app(tmp_path, ["letters"])

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Traceback" not in result.stderr


def test_a_missing_config_is_explained(tmp_path):
    result = run_app(tmp_path, [])

    assert result.returncode == 1
    assert "config.example.json" in result.stdout
    assert "Traceback" not in result.stderr
