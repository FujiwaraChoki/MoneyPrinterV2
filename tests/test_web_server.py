import json
import os
import re
import signal
import subprocess
import sys
import textwrap
import threading
import time

from pathlib import Path

import pytest
import requests

from automation_project import SRC_DIR, use_fake_twitter, use_fake_youtube
from test_web_support import ORIGIN, Browser, make_draft, running_server, use_project

import cache
import chatgpt
import config
import drafts
import schedules
import scheduler
import web.server

from web.server import Dashboard, DashboardError, run_dashboard

PASSWORD = "correct horse battery"


@pytest.fixture
def project(tmp_path, monkeypatch):
    return use_project(monkeypatch, tmp_path)


@pytest.fixture
def browser(project):
    browser = Browser()
    yield browser
    assert browser.dashboard.jobs.close(5)


# The page itself


def test_the_page_works_without_other_servers(browser):
    page = browser.get("/")

    assert page.status_code == 200
    policy = page.headers["content-security-policy"]
    assert "default-src 'none'" in policy and "unsafe" not in policy and "http" not in policy
    assert page.headers["x-content-type-options"] == "nosniff"
    # Neither inline code nor style, the policy would block it
    assert not re.search(r"<script(?![^>]*src=)|<style|\sstyle=|\son\w+=", page.text)

    static = web.server.STATIC_DIR
    for folder, _, names in os.walk(static):
        for name in names:
            path = os.path.relpath(os.path.join(folder, name), static).replace(os.sep, "/")
            response = browser.get(f"/{path}")
            assert response.status_code == 200
            if name.endswith((".js", ".css", ".html")):
                addresses = set(re.findall(r"https?://[^\s\"'`)]+", response.text))
                # Only links. The policy above keeps the page from loading anything from them.
                assert addresses <= {
                    "http://www.w3.org/2000/svg", "https://studio.youtube.com", "https://x.com/intent/post?text=${encodeURIComponent(text.value.trim(",
                    "https://console.groq.com/keys", "https://platform.openai.com/api-keys",
                    "https://openrouter.ai/settings/keys", "https://aistudio.google.com/apikey",
                    "https://www.pexels.com/api/key/", "https://www.assemblyai.com/dashboard/api-keys",
                }
                assert "innerHTML" not in response.text and "insertAdjacentHTML" not in response.text
    assert browser.get("/js/app.js").headers["content-type"].startswith("text/javascript")


def test_all_imports_of_the_page_exist():
    folder = os.path.join(web.server.STATIC_DIR, "js")
    for directory, _, names in os.walk(folder):
        for name in names:
            with open(os.path.join(directory, name), encoding="utf-8") as file:
                source = file.read()
            for imported, path in re.findall(r"^import \{([^}]+)\} from \"([^\"]+)\";", source, re.M):
                with open(os.path.join(directory, path), encoding="utf-8") as file:
                    exported = set(re.findall(r"^export (?:async )?(?:function|const) (\w+)", file.read(), re.M))
                assert {entry.split(" as ")[0].strip() for entry in imported.split(",")} <= exported


def test_the_generated_api_pages_are_off(browser):
    # They load scripts from a CDN
    assert [browser.get(path).status_code for path in ("/docs", "/redoc", "/openapi.json")] == [404] * 3
    assert browser.get("/api/nothing").json() == {"error": "There is nothing here.", "code": ""}


# Who may send requests


@pytest.mark.parametrize("host", [
    "evil.test", "127.0.0.1.evil.test", "localhost.evil.test:8765", "192.168.1.5:8765", "",
    "127.0.0.1@evil.test", "evil.test#127.0.0.1", "[::1", "localhost:x",
])
def test_other_hosts_are_refused(browser, host):
    response = browser.get("/api/session", headers={"Host": host})

    assert response.status_code == 421
    assert "token" not in response.text


@pytest.mark.parametrize("host", ["127.0.0.1:8765", "localhost:9999", "LOCALHOST", "[::1]:8765", "localhost."])
def test_local_hosts_are_accepted(browser, host):
    assert browser.get("/api/session", headers={"Host": host}).status_code == 200


def change(browser, **headers):
    sent = {"Origin": ORIGIN, "X-MPV2-Token": browser.dashboard.access.token, "Content-Type": "application/json", **headers}
    return browser.client.patch(
        "/api/settings", content='{"values": {"threads": 3}}',
        headers={name: value for name, value in sent.items() if value is not None},
    )


@pytest.mark.parametrize("headers, status", [
    ({}, 200),
    ({"Origin": None}, 403),
    ({"Origin": "null"}, 403),
    ({"Origin": "http://evil.test"}, 403),
    ({"Origin": "http://127.0.0.1:3000"}, 403),
    ({"Origin": "http://localhost:8765"}, 403),
    ({"Sec-Fetch-Site": "cross-site"}, 403),
    ({"X-MPV2-Token": None}, 403),
    ({"X-MPV2-Token": "wrong"}, 403),
    ({"X-MPV2-Token": b"\xe4"}, 403),
    ({"Content-Type": "text/plain"}, 415),
    ({"Content-Type": None}, 415),
])
def test_changes_need_the_same_origin_the_token_and_json(browser, headers, status):
    assert change(browser, **headers).status_code == status


def test_every_route_that_changes_something_is_protected(browser):
    draft = make_draft(cache_folder())
    app = browser.client.app
    routes = [
        (method, re.sub(r"\{(\w+)\}", lambda match: {"platform": "youtube", "draft_id": draft["id"]}.get(match[1], "x"), path))
        for path, methods in list_routes(app) for method in methods if method not in ("GET", "HEAD")
    ]

    assert len(routes) > 12
    for method, path in routes:
        no_token = browser.client.request(method, path, json={}, headers={"Origin": ORIGIN})
        other_site = browser.send(method, path, Origin="http://evil.test")
        assert other_site.status_code == 403, path
        # Logging in is how one gets the token
        assert no_token.status_code == 403 or path == "/api/login", path
    assert drafts.get_draft(draft["id"]) == draft


def cache_folder():
    return Path(config.ROOT_DIR)


def list_routes(app):
    return [(route.path, route.methods) for route in app.routes if getattr(route, "methods", None)]


def test_other_sites_cannot_read_data_or_videos(browser):
    for path in ("/api/drafts", "/api/session", "/media/x/video"):
        response = browser.get(path, headers={"Sec-Fetch-Site": "cross-site"})
        assert response.status_code == 403
        assert response.headers["cross-origin-resource-policy"] == "same-origin"
        assert "access-control-allow-origin" not in response.headers


def test_huge_requests_are_refused(browser):
    response = browser.send("PATCH", "/api/settings", {"values": {"twitter_language": "x" * 300_000}})

    assert (response.status_code, response.json()["error"]) == (413, "That is too much text.")


def test_invalid_input_is_explained_in_plain_words(browser):
    response = browser.send("POST", "/api/schedules", {"platform": "myspace"})

    assert response.status_code == 422
    assert response.json()["error"] == (
        "Something was not filled in correctly: account_id, platform, times."
    )


# Password


def test_a_password_is_asked_for(tmp_path, monkeypatch):
    use_project(monkeypatch, tmp_path, dashboard_password=PASSWORD)
    browser = Browser()

    assert browser.get("/api/session").json() == {
        "needs_login": True, "is_logged_in": False, "token": "", "hosted": None,
    }
    assert browser.get("/").status_code == 200
    for path in ("/api/drafts", "/api/settings", "/api/events", "/media/x/video"):
        assert (browser.get(path).status_code, browser.get(path).json()["code"]) == (401, "login")
    # Knowing the token is not enough
    assert browser.send("PATCH", "/api/settings", {"values": {}}).status_code == 401

    wrong = browser.client.post("/api/login", json={"password": "wrong"}, headers={"Origin": ORIGIN})
    assert (wrong.status_code, wrong.json()["error"]) == (401, "That password is not correct.")
    assert browser.client.post("/api/login", json={"password": PASSWORD}).status_code == 403

    login = browser.client.post("/api/login", json={"password": PASSWORD}, headers={"Origin": ORIGIN})
    cookie = login.headers["set-cookie"].lower()
    assert login.json() == {"token": browser.dashboard.access.token}
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert PASSWORD not in login.text + cookie
    assert browser.get("/api/drafts").status_code == 200

    assert browser.send("POST", "/api/logout").status_code == 200
    assert browser.get("/api/drafts").status_code == 401


def test_guessing_the_password_is_slowed_down(tmp_path, monkeypatch):
    use_project(monkeypatch, tmp_path, dashboard_password=PASSWORD)
    browser = Browser()

    def log_in(password):
        return browser.client.post("/api/login", json={"password": password}, headers={"Origin": ORIGIN}).status_code

    assert [log_in(str(number)) for number in range(7)] == [401] * 5 + [429] * 2
    assert log_in(PASSWORD) == 429
    now = time.time()
    monkeypatch.setattr("web.security.time.time", lambda: now + 61)
    assert log_in(PASSWORD) == 200


def test_a_new_password_logs_out_everybody_else(tmp_path, monkeypatch):
    use_project(monkeypatch, tmp_path, dashboard_password=PASSWORD)
    first = Browser()
    second = Browser(first.dashboard)
    for browser in (first, second):
        assert browser.client.post("/api/login", json={"password": PASSWORD}, headers={"Origin": ORIGIN}).status_code == 200

    response = first.send("PATCH", "/api/settings", {"values": {"dashboard_password": "a new and long one"}})

    assert response.status_code == 200 and "a new and long one" not in response.text
    assert first.get("/api/drafts").status_code == 200
    assert second.get("/api/drafts").status_code == 401


def log_in(browser, password=PASSWORD):
    response = browser.client.post("/api/login", json={"password": password}, headers={"Origin": ORIGIN})
    assert response.status_code == 200
    return browser


def test_a_password_changed_by_hand_logs_everybody_out(tmp_path, monkeypatch):
    use_project(monkeypatch, tmp_path, dashboard_password=PASSWORD)
    browser = log_in(Browser())
    # Other settings do not matter
    browser.send("PATCH", "/api/settings", {"values": {"threads": 3}})
    assert browser.get("/api/drafts").status_code == 200

    (tmp_path / "config.json").write_text(json.dumps({"dashboard_password": "a new and long one"}))

    assert browser.get("/api/drafts").status_code == 401
    assert browser.send("PATCH", "/api/settings", {"values": {"threads": 4}}).status_code == 401
    assert log_in(browser, "a new and long one").get("/api/drafts").status_code == 200


@pytest.mark.parametrize("others", [
    'prefs={"theme":"dark"}; ', "a[b]=1; ", "name=John Doe; ", "flag; ", "=; ;", "mpv2_session_1=x; ",
])
def test_cookies_of_other_programs_do_not_log_anybody_out(tmp_path, monkeypatch, others):
    use_project(monkeypatch, tmp_path, dashboard_password=PASSWORD)
    browser = log_in(Browser())
    ((name, value),) = browser.client.cookies.items()
    browser.client.cookies.clear()

    for header in (f"{others}{name}={value}", f"{name}={value}; {others}"):
        assert browser.get("/api/drafts", headers={"Cookie": header}).status_code == 200
    assert browser.get("/api/drafts", headers={"Cookie": f"{others}{name}=wrong"}).status_code == 401


def test_a_broken_config_does_not_open_the_dashboard(tmp_path, monkeypatch):
    use_project(monkeypatch, tmp_path, dashboard_password=PASSWORD)
    browser = Browser()
    assert browser.get("/api/drafts").status_code == 401

    (tmp_path / "config.json").write_text("{ broken")

    assert browser.get("/api/drafts").status_code == 401


@pytest.mark.parametrize("password", ["", "too short"])
def test_other_devices_need_a_long_password(tmp_path, monkeypatch, password):
    use_project(monkeypatch, tmp_path, dashboard_password=password)
    monkeypatch.setattr(web.server, "_open_socket", lambda *_: pytest.fail("It started to listen"))

    for host in ("0.0.0.0", "192.168.1.5", "::"):
        with pytest.raises(DashboardError, match="at least 12 characters"):
            run_dashboard(host=host, open_browser=False)


def test_a_dashboard_for_the_network_checks_names_and_keeps_its_password(tmp_path, monkeypatch):
    use_project(monkeypatch, tmp_path, dashboard_password=PASSWORD)
    monkeypatch.setattr("web.security.socket.gethostname", lambda: "workstation.lan")
    browser = Browser(Dashboard("0.0.0.0"), "http://192.168.1.5:8765")

    def status(host):
        return browser.get("/api/session", headers={"Host": host}).status_code

    assert [status(host) for host in ("192.168.1.5", "workstation.lan:8765", "workstation.local", "localhost")] == [200] * 4
    # A page of this name could point to the address with DNS rebinding
    assert [status(host) for host in ("evil.test", "192.168.1.5.nip.io")] == [421] * 2

    assert browser.client.post("/api/login", json={"password": PASSWORD}, headers=browser.headers).status_code == 200
    response = browser.send("PATCH", "/api/settings", {"values": {"dashboard_password": ""}})
    assert (response.status_code, "cannot be removed" in response.json()["error"]) == (400, True)


# Shorts


def test_a_short_is_made_edited_and_published(browser, monkeypatch):
    youtube = use_fake_youtube(monkeypatch)

    job = browser.send("POST", "/api/jobs/short", {"account_id": "yt-1", "topic": "  Index funds "}).json()
    assert (job["label"], job["account_name"]) == ("Index funds", "Channel yt-1")
    draft_id = browser.wait(job)["result"]["draft_id"]

    listed = browser.get("/api/drafts").json()
    assert [(draft["id"], draft["status"], draft["is_busy"]) for draft in listed] == [(draft_id, "draft", False)]

    edited = browser.send("PATCH", f"/api/drafts/{draft_id}", {"title": " A  better title ", "tags": ["a", "a", " b "]})
    assert (edited.json()["title"], edited.json()["tags"]) == ("A better title", ["a", "b"])

    # Nothing is published without a confirmation and a visibility
    for body in ({}, {"visibility": "public"}, {"visibility": "public", "confirm": False}, {"visibility": "all", "confirm": True}):
        assert browser.send("POST", f"/api/drafts/{draft_id}/publish", body).status_code == 422
    job = browser.send("POST", f"/api/drafts/{draft_id}/publish", {"visibility": "private", "confirm": True}).json()
    assert browser.wait(job)["result"]["url"] == "https://www.youtube.com/watch?v=abc"
    assert youtube.instances[-1].visibility == "private"
    assert youtube.instances[-1].metadata["title"] == "A better title"

    assert browser.get(f"/api/drafts/{draft_id}").json()["status"] == "published"
    again = browser.send("POST", f"/api/drafts/{draft_id}/publish", {"visibility": "private", "confirm": True})
    assert (again.status_code, again.json()["error"]) == (409, "This Short is already on YouTube.")
    assert browser.send("PATCH", f"/api/drafts/{draft_id}", {"title": "x"}).status_code == 409
    assert browser.send("DELETE", f"/api/drafts/{draft_id}").status_code == 200
    assert browser.get("/api/drafts").json() == []


def test_a_failed_short_shows_the_reason_without_the_key(tmp_path, monkeypatch):
    use_project(monkeypatch, tmp_path, nanobanana2_api_key="AIza-secret")
    browser = Browser()
    use_fake_youtube(monkeypatch).generate_error = RuntimeError("Gemini refused the key AIza-secret")

    job = browser.wait(browser.send("POST", "/api/jobs/short", {"account_id": "yt-1"}).json())

    assert (job["status"], job["label"]) == ("failed", "Surprise me")
    assert job["error"] == "Gemini refused the key [hidden]"


def test_a_job_that_waits_for_another_process_can_be_cancelled(browser, monkeypatch):
    youtube = use_fake_youtube(monkeypatch)
    draft = make_draft(cache_folder())
    release, is_held = threading.Event(), threading.Event()

    def work_elsewhere():
        with scheduler.exclusive_work():
            is_held.set()
            release.wait(10)

    thread = threading.Thread(target=work_elsewhere)
    thread.start()
    assert is_held.wait(5)
    try:
        assert browser.get("/api/status").json()["is_other_work_running"] is True
        job = browser.send("POST", f"/api/drafts/{draft['id']}/publish", {"visibility": "public", "confirm": True}).json()
        while "Waiting" not in browser.dashboard.jobs.snapshot()[0]["message"]:
            time.sleep(0.01)

        assert browser.send("DELETE", f"/api/drafts/{draft['id']}").status_code == 409
        assert browser.send("PATCH", f"/api/drafts/{draft['id']}", {"title": "x"}).status_code == 409
        assert browser.send("POST", f"/api/jobs/{job['id']}/cancel").status_code == 200
        assert browser.wait(job)["status"] == "cancelled"
    finally:
        release.set()
        thread.join(5)

    assert youtube.instances == []
    assert drafts.get_draft(draft["id"])["status"] == "draft"
    assert browser.send("POST", "/api/jobs/nope/cancel").status_code == 404


def test_shorts_need_a_complete_account(browser, project):
    cache.update_account("youtube", "yt-1", lambda account: account.pop("niche"))
    cache.add_account("twitter", {"id": "tw-2", "nickname": "Gone", "firefox_profile": str(project / "gone"), "topic": "x"})

    missing = browser.send("POST", "/api/jobs/short", {"account_id": "nope"})
    incomplete = browser.send("POST", "/api/jobs/short", {"account_id": "yt-1"})
    no_profile = browser.send("POST", "/api/posts/generate", {"account_id": "tw-2"})

    assert missing.status_code == 404
    assert "details of this account are missing" in incomplete.json()["error"]
    assert no_profile.json()["error"] == (
        "Gone: The Firefox profile of this account no longer exists. Pick another one."
    )


def test_drafts_do_not_need_a_firefox_profile(browser, monkeypatch):
    youtube = use_fake_youtube(monkeypatch)
    values = {"nickname": "Space", "subject": "Planets", "profile_id": ""}
    account = browser.send("POST", "/api/accounts/youtube", {"values": values}).json()
    assert (account["problem"], account["profile_id"]) == ("", "")
    assert "is missing. Pick one to publish" in account["publish_problem"]
    # Not silently the default one
    assert "firefox_profile" not in cache.get_account("youtube", account["id"])

    job = browser.wait(browser.send("POST", "/api/jobs/short", {"account_id": account["id"]}).json())
    assert job["status"] == "done", job

    refused = [
        browser.send("POST", f"/api/drafts/{job['result']['draft_id']}/publish", {"visibility": "private", "confirm": True}),
        browser.send("POST", "/api/schedules", {"platform": "youtube", "account_id": account["id"], "times": ["10:00"], "mode": "publish"}),
    ]
    for response in refused:
        assert response.status_code == 400
        assert "Firefox profile of 'Space' is missing. It is needed to publish" in response.json()["error"]
    assert len(youtube.instances) == 1

    schedule = browser.send("POST", "/api/schedules", {"platform": "youtube", "account_id": account["id"], "times": ["10:00"], "mode": "draft"})
    assert schedule.status_code == 200
    changed = browser.send("PATCH", f"/api/schedules/{schedule.json()['id']}", {"mode": "publish"})
    assert changed.status_code == 400


@pytest.mark.parametrize("draft_id", ["..", "%2e%2e", "..%2f..%2fconfig.json", "20260101-000000-abcdef", "%00", "a" * 300])
def test_only_real_drafts_are_served(browser, draft_id):
    make_draft(cache_folder())

    for path in (f"/api/drafts/{draft_id}", f"/media/{draft_id}/video", f"/media/{draft_id}/thumbnail"):
        response = browser.get(path)
        assert response.status_code == 404
        assert "configured-model" not in response.text


def test_videos_are_served_in_ranges(browser):
    draft = make_draft(cache_folder(), content=bytes(range(200)))
    path = f"/media/{draft['id']}/video"

    whole = browser.get(path)
    part = browser.get(path, headers={"Range": "bytes=10-19"})
    end = browser.get(path, headers={"Range": "bytes=-5"})
    beyond = browser.get(path, headers={"Range": "bytes=500-"})

    assert (whole.status_code, whole.headers["accept-ranges"], whole.content) == (200, "bytes", bytes(range(200)))
    assert (part.status_code, part.headers["content-range"], part.content) == (206, "bytes 10-19/200", bytes(range(10, 20)))
    assert end.content == bytes(range(195, 200))
    assert beyond.status_code == 416
    assert browser.get(f"/media/{draft['id']}/draft.json").status_code in (404, 422)
    assert browser.get(f"/media/{draft['id']}/thumbnail").headers["content-type"] == "image/jpeg"


def test_text_from_the_model_stays_text(browser):
    hostile = "<img src=x onerror=alert(1)>"
    draft = make_draft(cache_folder(), title=hostile, script="</script><script>alert(1)</script>")

    response = browser.get(f"/api/drafts/{draft['id']}")

    assert response.headers["content-type"] == "application/json"
    assert response.json()["title"] == hostile


# Posts


def test_a_post_is_suggested_and_published(browser, monkeypatch):
    twitter = use_fake_twitter(monkeypatch)

    job = browser.wait(browser.send("POST", "/api/posts/generate", {"account_id": "tw-1"}).json())
    assert job["result"] == {"text": "A post about finance"}
    assert twitter.posted == []

    assert browser.send("POST", "/api/posts/publish", {"account_id": "tw-1", "text": "Hi"}).status_code == 422
    assert browser.send("POST", "/api/posts/publish", {"account_id": "tw-1", "text": "  ", "confirm": True}).status_code == 400
    job = browser.wait(browser.send("POST", "/api/posts/publish", {"account_id": "tw-1", "text": " Edited ", "confirm": True}).json())
    assert (job["status"], twitter.posted) == ("done", ["Edited"])

    job = browser.wait(browser.send("POST", "/api/posts/publish", {"account_id": "tw-1", "text": "x" * 281, "confirm": True}).json())
    assert (job["status"], "281 of 280" in job["error"]) == ("failed", True)


def test_published_posts_are_listed_newest_first(browser):
    def add(account):
        account["posts"] = [
            {"content": "old", "date": "12/31/2025, 23:00:00"},
            {"content": "new", "date": "01/02/2026, 08:00:00"},
            {"content": "broken", "date": "yesterday"},
        ]

    cache.update_account("twitter", "tw-1", add)

    posts = browser.get("/api/posts").json()

    assert [(post["text"], post["date"]) for post in posts] == [
        ("new", "2026-01-02T08:00:00"), ("old", "2025-12-31T23:00:00"), ("broken", ""),
    ]


# Accounts and schedules


def test_an_account_is_added_edited_and_removed(browser, project):
    profile = browser.get("/api/profiles").json()[0]
    values = {"nickname": "Space", "subject": "Planets", "language": "German", "profile_id": profile["id"], "persona": "Calm"}

    created = browser.send("POST", "/api/accounts/youtube", {"values": {**values, "channel_id": "https://www.youtube.com/channel/UC" + "a" * 22}})
    assert created.status_code == 200
    account_id = created.json()["id"]
    stored = cache.get_account("youtube", account_id)
    assert stored == {
        "id": account_id, "nickname": "Space", "niche": "Planets", "language": "German", "persona": "Calm",
        "firefox_profile": str(project / "profile"), "channel_id": "UC" + "a" * 22, "videos": [],
    }

    edited = browser.send("PATCH", f"/api/accounts/youtube/{account_id}", {"values": {"persona": "", "channel_id": ""}})
    assert (edited.json()["persona"], edited.json()["nickname"]) == ("", "Space")
    assert "persona" not in cache.get_account("youtube", account_id)

    schedules.add_schedule("youtube", account_id, ["10:00"])
    kept = schedules.add_schedule("youtube", "yt-1", ["10:00"])
    assert browser.send("DELETE", f"/api/accounts/youtube/{account_id}").status_code == 200
    assert cache.get_account("youtube", account_id) is None
    assert [schedule["id"] for schedule in schedules.list_schedules()] == [kept["id"]]
    assert browser.send("DELETE", f"/api/accounts/youtube/{account_id}").status_code == 404


def test_a_path_from_the_page_is_never_used(browser, project):
    values = {"nickname": "A", "subject": "B", "firefox_profile": "/etc", "profile_id": "/etc"}

    refused = browser.send("POST", "/api/accounts/twitter", {"values": values})
    assert (refused.status_code, "no longer exists" in refused.json()["error"]) == (400, True)

    profile = browser.get("/api/profiles").json()[0]
    created = browser.send("POST", "/api/accounts/twitter", {"values": {**values, "profile_id": profile["id"]}})
    assert cache.get_account("twitter", created.json()["id"])["firefox_profile"] == str(project / "profile")


@pytest.mark.parametrize("values, problem", [
    ({"nickname": " "}, "The name is missing."),
    ({"subject": ""}, "What the channel is about is missing."),
    ({"persona": "x" * 2001}, "The voice and style is too long, it can have up to 2000 characters."),
    ({"channel_id": "@space"}, "That is not a channel ID. It starts with 'UC' and has 24 characters."),
])
def test_mistakes_in_the_account_form_are_explained(browser, values, problem):
    response = browser.send("PATCH", "/api/accounts/youtube/yt-1", {"values": values})

    assert (response.status_code, response.json()["error"]) == (400, problem)


def test_an_account_for_x_needs_a_firefox_profile(browser):
    response = browser.send("PATCH", "/api/accounts/twitter/tw-1", {"values": {"profile_id": ""}})
    problem = "Pick the Firefox profile that is logged in to this account."
    assert (response.status_code, response.json()["error"]) == (400, problem)


def test_firefox_profiles_are_found(project):
    folder = project / ".mozilla" / "firefox"
    (folder / "abc.default-release").mkdir(parents=True)
    (folder / "profiles.ini").write_text(
        "[Profile0]\nName=main\nIsRelative=1\nPath=abc.default-release\n"
        "[Profile1]\nName=gone\nIsRelative=1\nPath=missing\n"
    )

    profiles = {profile["name"]: profile["path"] for profile in web.server.account_forms.list_profiles()}

    assert profiles == {
        "profile (default in Settings)": str(project / "profile"),
        "main": str(folder / "abc.default-release"),
    }


def test_schedules_are_managed(browser):
    added = browser.send("POST", "/api/schedules", {"platform": "youtube", "account_id": "yt-1", "times": ["18:00", "9:05"], "mode": "draft"}).json()
    assert (added["times"], added["account_name"], added["enabled"]) == (["09:05", "18:00"], "Channel yt-1", True)
    assert added["next_run"][11:16] in added["times"]

    path = f"/api/schedules/{added['id']}"
    paused = browser.send("PATCH", path, {"enabled": False}).json()
    assert (paused["enabled"], paused["next_run"], paused["times"]) == (False, None, ["09:05", "18:00"])

    wrong = browser.send("PATCH", path, {"times": ["25:00"]})
    assert (wrong.status_code, "not a time of day" in wrong.json()["error"]) == (400, True)
    assert browser.send("POST", "/api/schedules", {"platform": "twitter", "account_id": "tw-1", "times": ["10:00"], "mode": "draft"}).status_code == 400
    assert browser.send("POST", "/api/schedules", {"platform": "youtube", "account_id": "nope", "times": ["10:00"]}).status_code == 404

    # Somebody edited the file by hand
    schedules.update_schedule(added["id"], account_id="gone")
    assert browser.get("/api/schedules").json()[0]["is_orphan"] is True
    assert browser.send("DELETE", path).status_code == 200
    assert browser.send("DELETE", path).status_code == 404


# The running server


def read_events(response):
    """Yields the data of the events of a stream."""
    for line in response.iter_lines(chunk_size=1, decode_unicode=True):
        if line.startswith("data: "):
            yield json.loads(line[6:])


def test_progress_is_streamed_and_survives_a_reload(project):
    dashboard = Dashboard()
    steps = [threading.Event() for _ in range(3)]

    def work(report):
        for number, step in enumerate(steps):
            assert step.wait(5)
            report("images", number / 3, f"Image {number + 1}")
        return {"draft_id": "d"}

    def read_until(events, condition):
        return next(jobs for jobs in events if condition(jobs))

    with running_server(dashboard) as url:
        with requests.get(f"{url}/api/events", stream=True, timeout=5) as stream:
            assert stream.headers["content-type"].startswith("text/event-stream")
            events = read_events(stream)
            assert next(events) == []
            dashboard.jobs.submit(web.server.Job("create_short", "Cats", work))
            assert read_until(events, bool)[0]["label"] == "Cats"
            steps[0].set()
            read_until(events, lambda jobs: jobs[0]["message"] == "Image 1")

        # The page was reloaded
        with requests.get(f"{url}/api/events", stream=True, timeout=5) as stream:
            events = read_events(stream)
            assert next(events)[0]["message"] == "Image 1"
            for step in steps:
                step.set()
            jobs = read_until(events, lambda jobs: jobs[0]["finished"])
        assert (jobs[0]["status"], jobs[0]["result"]) == ("done", {"draft_id": "d"})


def test_the_port_can_be_taken(project):
    listener = web.server._open_socket("127.0.0.1", 0)
    try:
        with pytest.raises(DashboardError, match="already be running in another terminal"):
            web.server._open_socket("127.0.0.1", listener.getsockname()[1])
    finally:
        listener.close()


@pytest.mark.parametrize("method, path, body", [
    ("GET", "", None), ("PATCH", "", {"title": "New"}), ("DELETE", "", None),
])
def test_a_crash_of_another_process_does_not_lock_the_draft(browser, project, method, path, body):
    draft = make_draft(project, status="publishing")

    assert browser.send(method, f"/api/drafts/{draft['id']}{path}", body).status_code == 200

    left = browser.get("/api/drafts").json()
    assert [entry["status"] for entry in left] == ([] if method == "DELETE" else ["failed"])


def test_a_crashed_upload_is_not_repeated_without_a_warning(browser, project, monkeypatch):
    youtube = use_fake_youtube(monkeypatch)
    draft = make_draft(project, status="publishing")
    path, body = f"/api/drafts/{draft['id']}/publish", {"visibility": "private", "confirm": True}

    refused = browser.send("POST", path, body)
    assert (refused.status_code, refused.json()["error"]) == (409, drafts.INTERRUPTED_MESSAGE)
    assert youtube.instances == []

    assert browser.wait(browser.send("POST", path, body).json())["status"] == "done"


def test_a_draft_that_another_process_publishes_stays_locked(browser, project, monkeypatch):
    draft = make_draft(project, status="publishing")
    monkeypatch.setattr(scheduler, "_try_work_lock", lambda timeout=0: False)

    for method, path, body in (
        ("PATCH", "", {"title": "New"}), ("DELETE", "", None), ("POST", "/publish", {"visibility": "private", "confirm": True}),
    ):
        response = browser.send(method, f"/api/drafts/{draft['id']}{path}", body)
        assert (response.status_code, response.json()["error"]) == (409, drafts.PUBLISHING_MESSAGE)
    assert browser.get("/api/drafts").json()[0]["status"] == "publishing"


@pytest.mark.skipif(os.name == "nt", reason="needs SIGINT")
def test_the_dashboard_starts_and_stops_cleanly(project):
    script = project / "run.py"
    script.write_text(textwrap.dedent(f"""
        import sys, time
        sys.path.insert(0, {SRC_DIR!r})
        import cache, config, drafts, scheduler
        for module in (config, cache, drafts, scheduler):
            module.ROOT_DIR = {str(project)!r}
        import web.server
        real = web.server.Dashboard
        def create(host):
            dashboard = real(host)
            def work(report):
                try:
                    while True:
                        report("images", 0.5, "Drawing")
                        time.sleep(0.01)
                finally:
                    print("cleaned up", flush=True)
            dashboard.jobs.submit(web.server.Job("create_short", "Cats", work))
            return dashboard
        web.server.Dashboard = create
        web.server.run_dashboard(port=0, open_browser=False)
        print("the end", flush=True)
    """))
    process = subprocess.Popen(
        [sys.executable, str(script)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8"
    )
    try:
        url = re.search(r"http://127\.0\.0\.1:\d+", process.stdout.readline())[0]
        assert requests.get(f"{url}/api/session", timeout=5).json()["token"]
        with requests.get(f"{url}/api/events", stream=True, timeout=5) as stream:
            assert next(read_events(stream))[0]["status"] == "running"
            process.send_signal(signal.SIGINT)
            output, _ = process.communicate(timeout=12)
    finally:
        process.kill()

    assert process.returncode == 0
    assert "cleaned up" in output and "the end" in output
    assert "Traceback" not in output


def test_signing_in_with_chatgpt(tmp_path, monkeypatch):
    use_project(monkeypatch, tmp_path)
    browser = Browser()

    class FakeLogin:
        logins = []

        def __init__(self, account_id):
            self.id, self.account_id, self.url = f"login-{len(self.logins)}", account_id, "https://auth.openai.com/x"
            self.status, self.message, self.is_first = "waiting", "", False
            self.logins.append(self)

        def cancel(self):
            self.status = "cancelled"

        def finish(self, address):
            if address != "right":
                raise chatgpt.ChatGPTError("This is not the address")
            self.status, self.is_first = "done", True

    monkeypatch.setattr(chatgpt, "Login", FakeLogin)
    assert browser.get("/api/chatgpt").json()["login"] is None
    assert browser.send("POST", "/api/chatgpt/finish", {"address": "right"}).status_code == 409
    assert browser.client.post("/api/chatgpt/login", json={}).status_code == 403

    started = browser.send("POST", "/api/chatgpt/login", {"account_id": "oaiapp_1"}).json()
    assert (started["url"], started["login"]["status"]) == ("https://auth.openai.com/x", "waiting")
    assert "url" not in browser.get("/api/chatgpt").json()
    browser.send("POST", "/api/chatgpt/login")
    assert [(login.account_id, login.status) for login in FakeLogin.logins] == [
        ("oaiapp_1", "cancelled"), (None, "waiting"),
    ]
    refused = browser.send("POST", "/api/chatgpt/finish", {"address": "wrong"})
    assert (refused.status_code, refused.json()["error"]) == (400, "This is not the address")
    login = browser.send("POST", "/api/chatgpt/finish", {"address": "right"}).json()["login"]
    assert (login["status"], login["is_first"]) == ("done", True)

    # The page never gets a token
    (tmp_path / ".mp" / "chatgpt.json").write_text(
        '{"host_id": "h", "active": "a", "accounts": {"a": {"email": "me@example.com", "access_token": "at-1",'
        ' "id_token": "it-1", "subject": "s-1", "scopes": ["chatgpt.tokens.use.direct"]}}}'
    )
    answer = browser.get("/api/chatgpt")
    assert (answer.json()["email"], answer.json()["can_use_plan"]) == ("me@example.com", True)
    assert not any(secret in answer.text for secret in ("at-1", "it-1", "s-1"))
    assert browser.send("POST", "/api/chatgpt/logout").json()["is_signed_in"] is False
