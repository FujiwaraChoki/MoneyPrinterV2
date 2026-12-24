import json
import os
import re
import shutil
import subprocess
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
from unittest.mock import patch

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
import drafts
import main
import pipeline
import scheduler
import schedules

YOUTUBE_MENU, TWITTER_MENU, AFFILIATE_MENU, OUTREACH_MENU, DRAFTS_MENU, DASHBOARD, QUIT = "1234567"
CHANNEL_ID = "UC" + "a1_-" * 5 + "zz"


@pytest.fixture
def project(tmp_path, monkeypatch):
    """An empty project folder with its own config, caches and output."""
    use_folder(monkeypatch, tmp_path)
    # The background thread has its own tests.
    monkeypatch.setattr(scheduler, "start", lambda: None)
    return tmp_path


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


@pytest.fixture
def youtube(project, monkeypatch):
    return use_fake_youtube(monkeypatch)


@pytest.fixture
def twitter(project, monkeypatch):
    return use_fake_twitter(monkeypatch)


# --- Input handling (#223) ---


def test_thousands_of_wrong_inputs_do_not_end_the_menu(project, answer):
    remaining = answer(*["abc", "", "0", "-1", "99", "²"] * 500, QUIT)

    main.main_menu()

    assert remaining == []


def test_letters_in_the_account_menus_do_not_crash(project, answer, youtube):
    add_youtube_account(project)
    remaining = answer(
        YOUTUBE_MENU, "1",
        "upload", "4", "often", "6",  # wrong option, CRON menu, wrong frequency, Quit
        "5", QUIT,
    )

    main.main_menu()

    assert remaining == []
    assert schedules.list_schedules() == []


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
        f"https://studio.youtube.com/channel/{CHANNEL_ID}/videos", "space", "German", "dry humour", QUIT,
    )

    main.main_menu()

    first, second = cache.get_accounts("youtube")
    assert first["id"] == "yt-1"
    assert second["nickname"] == "Second channel"
    assert second["channel_id"] == CHANNEL_ID
    assert second["language"] == "German"
    assert second["persona"] == "dry humour"
    assert second["videos"] == []


def test_the_channel_id_is_optional_and_checked(project, answer):
    answer(
        YOUTUBE_MENU, "y", "Main", str(project / "profile"),
        "@myhandle", "", "space", "", "", QUIT,
    )

    main.main_menu()

    (account,) = cache.get_accounts("youtube")
    assert "channel_id" not in account
    assert "persona" not in account
    assert account["language"] == "English"


def test_an_account_without_a_niche_is_not_saved(project, answer, capsys):
    answer(YOUTUBE_MENU, "y", "Main", str(project / "profile"), "", " ", "", "", QUIT)

    main.main_menu()

    assert cache.get_accounts("youtube") == []
    assert "The niche cannot be empty. The account was not created." in capsys.readouterr().out


def test_an_account_can_be_edited(project, answer):
    add_youtube_account(project, persona="old", channel_id=CHANNEL_ID)
    # nickname, profile, niche, language, channel ID, persona
    remaining = answer(YOUTUBE_MENU, "e", "1", "", "", "space", "", "-", "friendly", QUIT)

    main.main_menu()

    (account,) = cache.get_accounts("youtube")
    assert remaining == []
    assert (account["nickname"], account["niche"], account["persona"]) == ("Channel yt-1", "space", "friendly")
    assert "channel_id" not in account


@pytest.mark.parametrize("answers, message", [
    (("9",), "Invalid account selected"),
    (("1", "", "/nope", "", ""), "no Firefox profile folder at '/nope'. Nothing was changed"),
])
def test_a_mistake_while_editing_changes_nothing(project, answer, capsys, answers, message):
    add_twitter_account(project)
    before = cache.get_accounts("twitter")
    answer(TWITTER_MENU, "E", *answers, QUIT)

    main.main_menu()

    assert cache.get_accounts("twitter") == before
    assert message in capsys.readouterr().out


def test_another_twitter_account_can_be_added(project, answer):
    add_twitter_account(project)
    answer(TWITTER_MENU, "N", "Second", str(project / "profile"), "cats", "", QUIT)

    main.main_menu()

    assert [account["topic"] for account in cache.get_accounts("twitter")] == ["finance", "cats"]


def test_an_account_with_a_missing_firefox_profile_is_not_saved(project, answer, capsys):
    answer(TWITTER_MENU, "yes", "Bot", str(project / "nope"), QUIT)

    main.main_menu()

    assert cache.get_accounts("twitter") == []
    assert "no Firefox profile folder" in capsys.readouterr().out


def test_the_configured_firefox_profile_is_the_default(project, answer):
    (project / "config.json").write_text(json.dumps({"firefox_profile": str(project / "profile")}))
    answer(TWITTER_MENU, "yes", "Bot", "", "cats", "", QUIT)

    main.main_menu()

    assert cache.get_accounts("twitter")[0]["firefox_profile"] == str(project / "profile")


def test_only_publishing_needs_a_firefox_profile(project, answer, youtube, capsys):
    (project / "config.json").write_text(json.dumps({"ollama_model": "m"}))
    remaining = answer(
        YOUTUBE_MENU, "yes", "Space", "", "", "space", "", "",
        YOUTUBE_MENU, "1",
        "1", "", "",  # A Short about any topic that is not uploaded
        "4", "2", "yes",  # A schedule that publishes
        "4", "2", "no",  # and one that does not
        "5", QUIT,
    )

    main.main_menu()

    assert remaining == []
    (account,) = cache.get_accounts("youtube")
    assert "firefox_profile" not in account
    assert [draft["status"] for draft in drafts.list_drafts()] == ["draft"]
    assert [schedule["mode"] for schedule in schedules.list_schedules()] == ["draft"]
    assert "The Firefox profile of 'Space' is missing. It is needed to publish" in capsys.readouterr().out


def test_an_account_of_the_first_versions_has_a_language(project, answer, youtube):
    # They did not ask for one, and choosing such an account ended the app
    add_youtube_account(project)
    cache.update_account("youtube", "yt-1", lambda account: account.pop("language"))
    remaining = answer(YOUTUBE_MENU, "1", "1", "no", "5", QUIT)

    main.main_menu()

    assert remaining == []
    assert youtube.instances[0].settings[2] == "English"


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


def test_deleting_an_account_removes_only_its_jobs(project, answer, capsys):
    add_twitter_account(project, "tw-1")
    add_twitter_account(project, "tw-2")
    for account_id in ("tw-1", "tw-2"):
        schedules.add_schedule("twitter", account_id, ["10:00", "16:00"])
    answer(TWITTER_MENU, "d", "1", "y", QUIT)

    main.main_menu()

    assert [account["id"] for account in cache.get_accounts("twitter")] == ["tw-2"]
    assert [schedule["account_id"] for schedule in schedules.list_schedules()] == ["tw-2"]
    assert "scheduled jobs of this account were removed" in capsys.readouterr().out


# --- Creating a Short (#221) ---


def test_a_declined_video_is_kept_as_a_draft(project, answer, youtube, capsys):
    add_youtube_account(project)
    (project / ".mp" / "old.png").write_bytes(b"leftover")
    os.utime(project / ".mp" / "old.png", (0, 0))
    # A second video in the same session must not remove the first one either.
    answer(YOUTUBE_MENU, "1", "1", "no", "2", "My topic", "no", "5", QUIT)

    main.main_menu()

    saved = drafts.list_drafts()
    assert sorted(draft["topic"] for draft in saved) == ["ETFs", "My topic"]
    assert not (project / ".mp" / "old.png").exists()
    assert {youtube.instances[0].visibility, youtube.instances[1].visibility} == {"not uploaded"}
    printed = capsys.readouterr().out
    assert drafts.draft_file(saved[0]["id"], "video") in printed
    assert "can take several minutes" in printed


def test_an_accepted_video_is_uploaded(project, answer, youtube):
    add_youtube_account(project)
    answer(YOUTUBE_MENU, "1", "1", "y", "5", QUIT)

    with patch("pipeline.maybe_crosspost_youtube_short", autospec=True) as crosspost:
        main.main_menu()

    (draft,) = drafts.list_drafts()
    assert draft["status"] == "published"
    crosspost.assert_called_once_with(
        video_path=drafts.draft_file(draft["id"], "video"), title="Why ETFs? #money", interactive=True
    )


@pytest.mark.parametrize("result", [False, RuntimeError("no Firefox")])
def test_a_failed_upload_keeps_the_video(project, answer, youtube, capsys, result):
    add_youtube_account(project)
    youtube.upload_result = result
    remaining = answer(YOUTUBE_MENU, "1", "1", "yes", "5", QUIT)

    main.main_menu()

    assert remaining == []
    assert [draft["status"] for draft in drafts.list_drafts()] == ["failed"]
    assert "Publishing failed" in capsys.readouterr().out


@pytest.mark.parametrize("failure, message", [
    (RuntimeError("Ollama is not running"), "Creating the Short failed: Ollama is not running"),
    (KeyboardInterrupt(), "Creating the Short was cancelled"),
])
def test_a_failed_generation_leads_back_to_the_menu(project, answer, youtube, capsys, failure, message):
    add_youtube_account(project)
    youtube.generate_error = failure
    remaining = answer(YOUTUBE_MENU, "1", "1", "5", QUIT)

    main.main_menu()

    assert remaining == []
    assert message in capsys.readouterr().out
    # Otherwise every scheduled job would wait forever.
    assert not scheduler.is_work_running()


def test_identical_videos_get_their_own_numbers(project, capsys):
    video = {"date": "2026-01-01", "title": "Same"}
    add_youtube_account(project, videos=[video, dict(video), {"date": "2026-01-02", "title": "x" * 61}])

    main.show_videos("yt-1")

    printed = capsys.readouterr().out
    assert re.findall(r"^\|\s+(\d+)", printed, re.MULTILINE) == ["1", "2", "3"]
    assert "Same..." not in printed
    assert "x" * 60 + "..." in printed


# --- Drafts ---


@pytest.fixture
def draft(project, youtube):
    add_youtube_account(project)
    return pipeline.create_short("yt-1")


def test_a_draft_can_be_read_edited_and_published(answer, youtube, draft, capsys):
    remaining = answer(DRAFTS_MENU, "1", "1", "3", "Better", "One\\nTwo", "2", "y", QUIT)

    main.main_menu()

    assert remaining == []
    assert "Buy the whole market." in capsys.readouterr().out
    metadata, _, _ = youtube.instances[-1].uploaded
    assert (metadata["title"], metadata["description"]) == ("Better", "One\nTwo")
    assert drafts.get_draft(draft["id"])["status"] == "published"


def test_a_published_draft_cannot_be_edited(answer, draft, capsys):
    drafts.update_draft(draft["id"], status="published")
    # No question about the new title
    remaining = answer(DRAFTS_MENU, "1", "3", "5", QUIT)

    main.main_menu()

    assert remaining == []
    assert "This Short is already on YouTube" in capsys.readouterr().out


def test_the_user_is_warned_before_a_crashed_upload_is_repeated(answer, youtube, draft, capsys):
    drafts.update_draft(draft["id"], status="publishing")
    remaining = answer(DRAFTS_MENU, "1", "2", "", "5", QUIT)

    main.main_menu()

    assert remaining == []
    assert drafts.INTERRUPTED_MESSAGE in capsys.readouterr().out
    assert len(youtube.instances) == 1


def test_nothing_happens_to_a_draft_without_a_yes(answer, youtube, draft):
    remaining = answer(DRAFTS_MENU, "1", "2", "", "4", "", "3", "", "", "5", DRAFTS_MENU, "9", QUIT)

    main.main_menu()

    assert remaining == []
    assert drafts.list_drafts() == [draft]
    assert len(youtube.instances) == 1


def test_a_draft_can_be_deleted(answer, draft, capsys):
    answer(DRAFTS_MENU, "1", "4", "y", DRAFTS_MENU, QUIT)

    main.main_menu()

    assert drafts.list_drafts() == []
    assert "There are no drafts" in capsys.readouterr().out


# --- The dashboard ---


@pytest.mark.parametrize("result, message", [
    (None, None), (KeyboardInterrupt(), "cancelled"), (RuntimeError("port in use"), "port in use"),
])
def test_closing_the_dashboard_leads_back_to_the_menu(project, answer, monkeypatch, capsys, result, message):
    started = []

    def run_dashboard():
        if result:
            raise result

    monkeypatch.setitem(sys.modules, "web", types.SimpleNamespace(run_dashboard=run_dashboard))
    monkeypatch.setattr(scheduler, "start", lambda: started.append(True))
    remaining = answer(DASHBOARD, QUIT)

    main.main_menu()

    assert remaining == []
    # The dashboard has stopped it
    assert started == [True]
    assert message is None or message in capsys.readouterr().out


# --- Scheduling ---


@pytest.mark.parametrize("choice, times", [
    (("2",), ["10:00", "16:00"]),
    (("3",), ["08:00", "12:00", "18:00"]),
    (("4", "soon", "18:30, 9:15"), ["09:15", "18:30"]),
])
@pytest.mark.parametrize("platform", ["youtube", "twitter"])
def test_every_frequency_creates_a_schedule(project, answer, capsys, platform, choice, times):
    if platform == "youtube":
        add_youtube_account(project)
        answer(YOUTUBE_MENU, "1", "4", *choice, "yes", "5", QUIT)
    else:
        add_twitter_account(project)
        answer(TWITTER_MENU, "1", "3", *choice, "4", QUIT)

    main.main_menu()

    (schedule,) = schedules.list_schedules()
    assert (schedule["platform"], schedule["times"], schedule["mode"]) == (platform, times, "publish")
    assert "only runs while MPV2 is open" in capsys.readouterr().out


def test_once_a_day_starts_tomorrow_and_can_be_limited_to_drafts(project, answer):
    from datetime import datetime, timedelta

    add_youtube_account(project)
    answer(YOUTUBE_MENU, "1", "4", "1", "no", "5", QUIT)

    main.main_menu()

    (schedule,) = schedules.list_schedules()
    assert schedule["mode"] == "draft"
    assert schedules.get_next_run(schedule) > datetime.now() + timedelta(hours=23, minutes=55)
    assert schedules.get_due_time(schedule, datetime.now() - timedelta(minutes=5)) is None


def test_a_job_can_be_replaced_and_removed(project, answer, capsys):
    add_twitter_account(project)
    answer(TWITTER_MENU, "1", "3", "3", "3", "2", "3", "6", "4", QUIT)
    main.main_menu()
    assert [schedule["times"] for schedule in schedules.list_schedules()] == [["10:00", "16:00"]]

    answer(TWITTER_MENU, "1", "3", "5", "3", "4", "", "4", QUIT)
    main.main_menu()
    assert schedules.list_schedules() == []
    printed = capsys.readouterr().out
    assert "Current job: publish at 10:00, 16:00" in printed
    assert "Removed the CRON Job" in printed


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


def test_a_product_can_be_deleted(project, answer):
    for number in (1, 2):
        cache.add_product({
            "id": f"p-{number}", "affiliate_link": f"https://example.com/{number}", "twitter_uuid": "x",
        })
    answer(AFFILIATE_MENU, "d", "2", "no", AFFILIATE_MENU, "d", "7", AFFILIATE_MENU, "d", "1", "y", QUIT)

    main.main_menu()

    assert [product["id"] for product in cache.get_products()] == ["p-2"]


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


def test_posting_closes_the_browser_even_if_it_fails(project, answer, twitter, capsys):
    add_twitter_account(project)
    twitter.error = RuntimeError("not logged in")
    remaining = answer(TWITTER_MENU, "1", "1", "4", QUIT)

    main.main_menu()

    assert remaining == []
    assert twitter.instances[-1].quits == 1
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
        shutil.copytree(
            os.path.join(ROOT_DIR, name), project / name, ignore=shutil.ignore_patterns("__pycache__")
        )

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


def test_the_only_model_is_not_asked_for(project, answer, monkeypatch, capsys):
    (project / "config.json").write_text("{}")
    monkeypatch.setattr(main, "list_models", lambda: ["only:1b"])
    answer()

    main.choose_model()

    assert "Using model: only:1b" in capsys.readouterr().out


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


def test_chatgpt_signs_in_before_the_menu(monkeypatch, capsys):
    commands, problems = [], ["not signed in", None]
    monkeypatch.setattr(main, "get_llm_provider", lambda: "chatgpt")
    monkeypatch.setattr(main.chatgpt, "get_problem", lambda: problems[0])
    monkeypatch.setattr(main, "find_model", lambda: "gpt-big")
    monkeypatch.setattr(
        main.subprocess, "run",
        lambda command, **_: commands.append(command[-2:]) or subprocess.CompletedProcess(command, len(commands) - 1),
    )
    main.choose_model()
    assert commands == [["chatgpt", "login"]]
    assert "gpt-big" in capsys.readouterr().out

    with pytest.raises(SystemExit):
        main.choose_model()
    problems.reverse()
    main.choose_model()
    assert len(commands) == 2
