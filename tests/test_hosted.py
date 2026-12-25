"""The hosted version: who gets in, that users never see each other, and the limits."""
import asyncio
import json
import os
import re
import sys
import threading
import time

from datetime import datetime, timedelta, timezone

import pytest

from fastapi.testclient import TestClient

from automation_project import SRC_DIR
from test_web_support import write_thumbnail

import config
import drafts

from config import ConfigError, get_data_dir, use_data_dir
from hosted import render, start, workspace
from hosted.limits import Limits, LimitsError, load_limits
from hosted.mail import Mailer, MailError
from hosted.render import Slots, WorkError, WorkTimeout, run_worker
from hosted.server import HostedApp, get_address
from hosted.store import Store, StoreError, clean_email, get_mailbox
from web.jobs import JobCancelled

URL = "https://mp.example.com"
PASSWORD = "correct horse battery"


class Inbox:
    """Takes the emails instead of a mail server."""

    def __init__(self):
        self.mails = []
        self.is_broken = False

    def send(self, recipient, subject, text):
        if self.is_broken:
            raise MailError("SMTPAuthenticationError: secret details")
        self.mails.append((recipient, subject, text))

    def token(self):
        return re.search(rf"{re.escape(URL)}/app#/password/(\S+)", self.mails[-1][2])[1]


class Visitor:
    """A browser with its own cookies, which sends requests like the page does."""

    def __init__(self, app, address="192.0.2.1", url=URL):
        self.client = TestClient(app, base_url=url, raise_server_exceptions=False)
        self.headers = {"Origin": url, "X-Forwarded-For": f"10.9.9.9, {address}"}

    def get(self, path, **headers):
        return self.client.get(path, headers={**self.headers, **headers})

    def send(self, method, path, body=None, **headers):
        return self.client.request(method, path, json=body or {}, headers={**self.headers, **headers})

    def post(self, path, body=None, **headers):
        return self.send("POST", path, body, **headers)

    def refresh(self):
        session = self.get("/api/session").json()
        self.headers["X-MPV2-Token"] = session["token"]
        return session


@pytest.fixture
def inbox():
    return Inbox()


@pytest.fixture
def make_app(tmp_path, monkeypatch, inbox):
    monkeypatch.setenv("MPV2_HOSTED", "1")
    monkeypatch.delenv("MPV2_DATA_DIR", raising=False)
    monkeypatch.setattr(drafts, "_create_thumbnail", write_thumbnail)
    apps = []

    def make(**limits):
        values = {"public_url": URL, "data_dir": str(tmp_path / "data"), "free_gigabytes": 0, **limits}
        app = HostedApp(Limits(**values), inbox)
        apps.append(app)
        return app

    yield make
    for app in apps:
        app.workspaces.close_all(5)
        app.store.close()


@pytest.fixture
def app(make_app):
    return make_app()


@pytest.fixture
def join(inbox):
    """Signs somebody up through the email."""

    def join(app, email="ann@example.com", address="192.0.2.1"):
        visitor = Visitor(app, address)
        assert visitor.post("/api/link", {"email": email}).status_code == 200
        response = visitor.post("/api/password", {"token": inbox.token(), "password": PASSWORD})
        assert response.status_code == 200, response.text
        assert visitor.refresh()["is_logged_in"]
        return visitor

    return join


@pytest.fixture
def finish(monkeypatch):
    """Makes videos without rendering them. Waits for "gate" if a test closes it."""
    gate = threading.Event()
    gate.set()

    def run(data_dir, task, report, minutes, on_ready=None):
        assert get_data_dir() == data_dir
        report("topic", 0.0, "Thinking...")
        while not gate.wait(0.02):
            report("topic", 0.0, "Thinking...")
        if task["topic"] == "broken":
            raise WorkError("The groq_api_key in config.json is wrong.")
        if task["topic"] == "slow":
            raise WorkTimeout("Too slow")
        assert on_ready() > 0
        report("voice", 0.0, "Speaking...")
        video = os.path.join(data_dir, "finished.mp4")
        with open(video, "wb") as file:
            file.write(b"video of " + os.path.basename(data_dir).encode())

        class Finished:
            video_path = video
            metadata = {"title": task["topic"], "description": "", "tags": []}
            subject, script = task["topic"], "Script"
            _account_uuid, _account_nickname = task["account_id"], "Channel"

        draft = drafts.create_draft(Finished())
        return {"draft_id": draft["id"], "title": draft["title"]}

    monkeypatch.setattr(workspace, "run_worker", run)
    return gate


def add_channel(visitor, platform="youtube", name="Channel"):
    response = visitor.post(f"/api/accounts/{platform}", {"values": {"nickname": name, "subject": "Cats"}})
    assert response.status_code == 200, response.text
    return response.json()["id"]


def make_short(visitor, channel, topic="Cats"):
    return visitor.post("/api/jobs/short", {"account_id": channel, "topic": topic})


def get_dashboard(app, email="ann@example.com"):
    return app.workspaces._open[app.store.find_user(email)["id"]][0]


def wait_until(condition):
    for _ in range(500):
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError("This took too long")


def wait_for_jobs(app, email="ann@example.com"):
    wait_until(lambda: all(job["finished"] for job in get_dashboard(app, email).jobs.snapshot()))
    return get_dashboard(app, email).jobs.snapshot()


# Signing up


def test_signing_up_logging_out_and_in(app, inbox, join):
    ann = join(app, " Ann@Example.com ")

    assert inbox.mails[0][0] == "ann@example.com" and "sign" in inbox.mails[0][1]
    session = ann.refresh()
    assert session["hosted"]["email"] == "ann@example.com" and session["hosted"]["usage"]["shorts_per_day"] == 3
    assert ann.get("/api/drafts").json() == []
    assert ann.post("/api/logout").status_code == 200
    assert ann.get("/api/drafts").json()["code"] == "login"

    assert ann.post("/api/login", {"email": "ann@example.com", "password": "wrong password"}).status_code == 401
    assert ann.post("/api/login", {"email": "Ann@example.com", "password": PASSWORD}).status_code == 200
    assert ann.refresh()["is_logged_in"]


def test_the_cookie_only_goes_to_this_site_over_https(app, inbox):
    visitor = Visitor(app)
    visitor.post("/api/link", {"email": "ann@example.com"})
    cookie = visitor.post("/api/password", {"token": inbox.token(), "password": PASSWORD}).headers["set-cookie"]

    assert cookie.startswith("__Host-mpv2=")
    assert {"HttpOnly", "Path=/", "SameSite=strict", "Secure"} <= set(cookie.split("; "))
    assert "Domain" not in cookie


def test_a_link_works_once_and_a_new_password_logs_out_everywhere(app, inbox, join):
    ann = join(app)
    first = inbox.token()
    thief = Visitor(app)
    assert thief.post("/api/password", {"token": first, "password": PASSWORD}).status_code == 400

    other = Visitor(app)
    other.post("/api/link", {"email": "ann@example.com"})
    assert "new MoneyPrinter password" in inbox.mails[-1][1]
    assert other.post("/api/password", {"token": inbox.token(), "password": "short"}).status_code == 400
    assert other.post("/api/password", {"token": inbox.token(), "password": "another long one"}).status_code == 200

    assert ann.get("/api/drafts").status_code == 401
    assert ann.post("/api/login", {"email": "ann@example.com", "password": PASSWORD}).status_code == 401
    assert app.store.count_users() == 1


def test_the_answer_does_not_tell_who_has_an_account(app, join):
    join(app)
    visitor = Visitor(app, "192.0.2.7")

    answers = [visitor.post("/api/link", {"email": email}) for email in ("ann@example.com", "bob@example.com")]
    assert answers[0].json() == answers[1].json() == {}
    logins = [visitor.post("/api/login", {"email": email, "password": "wrong password"})
              for email in ("ann@example.com", "bob@example.com")]
    assert logins[0].json() == logins[1].json() and logins[0].status_code == 401


@pytest.mark.parametrize("email", [
    "", "ann", "ann@localhost", "ann@example.com\nBcc: bob@example.com", "ann@example.com, bob@example.com",
    "<ann@example.com>", "a" * 65 + "@example.com", "ann@-.com" + "x" * 260, "änn@example.com",
])
def test_only_real_addresses_get_an_email(app, inbox, email):
    assert Visitor(app).post("/api/link", {"email": email}).status_code in (400, 422)
    assert inbox.mails == []


def test_one_mailbox_has_one_account(app, join):
    assert get_mailbox("a.n.n+x@googlemail.com") == "ann@gmail.com"
    assert get_mailbox("a.nn+x@example.com") == "a.nn@example.com"
    join(app, "a.nn@gmail.com")
    join(app, "ann+second@gmail.com")
    assert [user["email"] for user in app.store.list_users()] == ["a.nn@gmail.com"]


def test_guessing_and_flooding_is_slowed_down(app, inbox):
    visitor = Visitor(app)
    codes = [visitor.post("/api/login", {"email": f"{i}@example.com", "password": "wrong password"}).status_code for i in range(11)]
    assert codes == [401] * 10 + [429]
    # Somebody else is not affected, and a made up address in the header changes nothing
    assert Visitor(app, "192.0.2.9").post("/api/login", {"email": "a@example.com", "password": "x"}).status_code == 401
    visitor.headers["X-Forwarded-For"] = "198.51.100.4, 192.0.2.1"
    assert visitor.post("/api/login", {"email": "a@example.com", "password": "x"}).status_code == 429

    for _ in range(4):
        assert visitor.post("/api/link", {"email": "ann@example.com"}).status_code == 200
    # One address gets three per hour, whoever asks for them
    assert len(inbox.mails) == 3
    assert [visitor.post("/api/link", {"email": f"b{i}@example.com"}).status_code for i in range(2)] == [200, 429]


def test_nobody_can_lock_out_somebody_else(app, inbox, join):
    ann = join(app)
    ann.post("/api/logout")
    for number in range(100):
        guess = {"email": f"ann+{number}@example.com", "password": "wrong password"}
        assert Visitor(app, f"198.51.100.{number}").post("/api/login", guess).status_code == 401
    # Other names of the mailbox do not help to guess more often
    right = {"email": "ann+x@example.com", "password": PASSWORD}
    assert Visitor(app, "203.0.113.5").post("/api/login", right).status_code == 429
    assert ann.post("/api/login", {"email": "ann@example.com", "password": PASSWORD}).status_code == 200


def test_the_right_password_does_not_use_up_tries(app, join):
    ann = join(app)
    for _ in range(12):
        assert ann.post("/api/login", {"email": "ann@example.com", "password": PASSWORD}).status_code == 200


def test_people_who_sign_up_do_not_use_up_the_emails_of_users(make_app, inbox, join):
    app = make_app(emails_per_day=3)
    join(app)
    codes = [Visitor(app, f"192.0.2.{i + 20}").post("/api/link", {"email": f"x{i}@example.com"}).status_code for i in range(4)]
    assert codes == [200, 200, 503, 503]
    assert Visitor(app, "192.0.2.50").post("/api/link", {"email": "ann@example.com"}).status_code == 200
    assert inbox.mails[-1][0] == "ann@example.com"


def test_a_large_ipv6_network_is_limited_too(app):
    codes = [
        Visitor(app, f"2001:db8:1:{i:x}::1").post("/api/link", {"email": f"x{i}@example.com"}).status_code
        for i in range(12)
    ]
    assert codes == [200] * 10 + [429] * 2


def test_large_and_unfinished_requests_are_refused(app, monkeypatch):
    visitor = Visitor(app)
    assert visitor.post("/api/login", {"email": "a@example.com", "password": "x" * 9000}).status_code == 413

    monkeypatch.setattr("web.security.BODY_SECONDS", 0.05)
    sent = []

    async def receive():
        if not sent:
            sent.append(None)
            return {"type": "http.request", "body": b"{", "more_body": True}
        await asyncio.sleep(5)

    async def send(message):
        sent.append(message)

    headers = {"host": "mp.example.com", "origin": URL, "content-type": "application/json"}
    asyncio.run(app({
        "type": "http", "method": "POST", "path": "/api/login", "raw_path": b"/api/login", "query_string": b"",
        "headers": [(key.encode(), value.encode()) for key, value in headers.items()],
    }, receive, send))
    assert sent[1]["status"] == 408


def test_the_number_of_users_and_emails_is_limited(make_app, inbox, join):
    app = make_app(max_users=1, emails_per_day=2)
    join(app)
    assert Visitor(app, "192.0.2.2").post("/api/link", {"email": "bob@example.com"}).status_code == 503
    for _ in range(2):
        assert Visitor(app, "192.0.2.3").post("/api/link", {"email": "ann@example.com"}).status_code == 200
    app.store.set_blocked(app.store.find_user("ann@example.com")["id"], False)
    assert len(inbox.mails) == 3


def test_a_broken_mail_server_is_not_explained_to_visitors(app, inbox, capsys):
    inbox.is_broken = True
    response = Visitor(app).post("/api/link", {"email": "ann@example.com"})
    assert response.status_code == 502 and "secret" not in response.text
    assert "secret details" in capsys.readouterr().err


def test_addresses_of_one_ipv6_network_count_as_one():
    class Request:
        client = None

        def __init__(self, value):
            self.headers = {"x-forwarded-for": value}

    assert get_address(Request("2001:db8:1:2::5")) == get_address(Request("2001:db8:1:2:ffff::9"))
    assert get_address(Request("nonsense")) == "unknown"


# Who may do what


def test_nothing_is_shown_without_a_login(app):
    visitor = Visitor(app)
    assert visitor.get("/").status_code == 200 and visitor.get("/js/app.js").status_code == 200
    assert visitor.get("/api/health").json() == {"ok": True}
    for path in ("/api/drafts", "/api/settings", "/api/events", "/api/usage", "/media/x/video", "/api/nothing"):
        response = visitor.get(path)
        assert (response.status_code, response.json()["code"]) == (401, "login")
    assert visitor.post("/api/jobs/short").status_code == 401
    assert not visitor.get("/api/session").json()["token"]


def test_visitors_see_the_first_page_and_users_the_app(app, join):
    visitor, user = Visitor(app), join(app)
    first = visitor.get("/")
    assert "Print a Short" in first.text and "Print a Short" not in user.get("/").text
    # Browsers must not show the one to somebody who should see the other
    assert first.headers["cache-control"] == "no-cache" and "cookie" in first.headers["vary"].lower()
    assert visitor.get("/app").text == user.get("/").text == user.get("/app").text
    # Everything the page names exists
    names = set(re.findall(r'(?:src|href|poster)="((?:landing/|icon)[^"]+)"', first.text))
    names |= {name.removeprefix(f"{URL}/") for name in re.findall(r'og:image" content="([^"]+)"', first.text)}
    assert len(names) > 10
    for name in names:
        assert visitor.get(f"/{name}").status_code == 200, name
    assert visitor.get("/landing/../server.py").status_code == 404
    assert visitor.get("/landing/%2e%2e/server.py").status_code == 404


def test_other_websites_cannot_send_requests(app, join):
    ann = join(app)
    for headers in ({"Origin": "https://evil.test"}, {"Origin": "null"}, {"Sec-Fetch-Site": "cross-site"}):
        assert ann.post("/api/login", {"email": "a@example.com", "password": "x"}, **headers).status_code == 403
        assert ann.send("PATCH", "/api/settings", {"values": {}}, **headers).status_code == 403
    assert ann.send("PATCH", "/api/settings", {"values": {}}, **{"X-MPV2-Token": "wrong"}).status_code == 403
    for host in ("evil.test", "127.0.0.1", "localhost:8765", "192.0.2.5"):
        assert ann.get("/api/session", Host=host).status_code == 421


def test_users_only_see_their_own_things(app, join, finish):
    ann, bob = join(app), join(app, "bob@example.com", "192.0.2.2")
    channel = add_channel(ann, name="Ann's channel")
    ann.send("PATCH", "/api/settings", {"values": {"groq_api_key": "gsk-of-ann"}})
    assert make_short(ann, channel, "Ann's topic").status_code == 200
    draft = wait_for_jobs(app)[0]["result"]["draft_id"]
    assert ann.get(f"/media/{draft}/video").content.startswith(b"video of ")

    assert bob.get("/api/drafts").json() == [] and bob.get("/api/accounts").json() == []
    assert get_dashboard(app, "bob@example.com").jobs.snapshot() == []
    for method, path in (("GET", f"/api/drafts/{draft}"), ("PATCH", f"/api/drafts/{draft}"), ("DELETE", f"/api/drafts/{draft}"),
                         ("GET", f"/media/{draft}/video"), ("DELETE", f"/api/accounts/youtube/{channel}")):
        assert bob.send(method, path).status_code == 404, path
    assert make_short(bob, channel).status_code == 404
    settings = bob.get("/api/settings").text
    assert "gsk-of-ann" not in ann.get("/api/settings").text and '"key":"groq_api_key"' in settings
    fields = {entry["key"]: entry for group in bob.get("/api/settings").json()["groups"] for entry in group["fields"]}
    assert not fields["groq_api_key"]["is_set"]
    # The token of one user does not work for another one
    assert bob.send("PATCH", "/api/settings", {"values": {}}, **{"X-MPV2-Token": ann.headers["X-MPV2-Token"]}).status_code == 403
    assert ann.get(f"/api/drafts/{draft}").status_code == 200


def test_many_users_at_the_same_time_stay_apart(app, join):
    visitors = [join(app, f"user{i}@example.com", f"192.0.2.{i + 10}") for i in range(4)]
    problems = []

    def use(number, visitor):
        for step in range(8):
            language = f"Language {number}-{step}"
            visitor.send("PATCH", "/api/settings", {"values": {"edge_tts_voice": language}})
            groups = visitor.get("/api/settings").json()["groups"]
            value = next(entry["value"] for group in groups for entry in group["fields"] if entry["key"] == "edge_tts_voice")
            if value != language:
                problems.append((language, value))

    threads = [threading.Thread(target=use, args=entry) for entry in enumerate(visitors)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert problems == []


def test_without_a_user_no_file_is_touched(monkeypatch):
    monkeypatch.setenv("MPV2_HOSTED", "1")
    monkeypatch.delenv("MPV2_DATA_DIR", raising=False)
    with pytest.raises(ConfigError):
        get_data_dir()
    with use_data_dir("/some/user"):
        assert get_data_dir() == "/some/user"
    with pytest.raises(ConfigError):
        drafts.list_drafts()


def test_the_keys_of_the_operator_are_never_used(app, join, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "key-of-the-operator")
    join(app)
    with use_data_dir(get_dashboard(app).folder):
        assert config.get_groq_api_key() == ""


def test_one_user_cannot_take_all_connections(app, join, monkeypatch):
    ann, bob = join(app), join(app, "bob@example.com", "192.0.2.2")
    get_dashboard(app).requests = workspace.MAX_REQUESTS
    assert ann.get("/api/drafts").status_code == 429
    assert bob.get("/api/drafts").status_code == 200
    get_dashboard(app).requests = 0
    assert ann.get("/api/drafts").status_code == 200


def test_one_slow_service_does_not_keep_others_waiting(app, join, monkeypatch):
    ann, bob = join(app), join(app, "bob@example.com", "192.0.2.2")
    gate = threading.Event()
    monkeypatch.setattr("llm_provider.list_models", lambda: gate.wait(5) and [])
    first = threading.Thread(target=ann.get, args=("/api/models",))
    first.start()
    wait_until(lambda: get_dashboard(app)._listing.locked())
    assert ann.get("/api/models").status_code == 429
    assert bob.get("/api/settings").status_code == 200
    gate.set()
    first.join()
    codes = [ann.get("/api/models").status_code for _ in range(31)]
    assert codes[0] == 200 and codes[-1] == 429


# What the hosted version cannot do


def test_users_cannot_choose_what_the_server_connects_to(app, join):
    ann = join(app)
    keys = {entry["key"]: entry for group in ann.get("/api/settings").json()["groups"] for entry in group["fields"]}
    assert not any(entry["kind"] in ("url", "profile") for entry in keys.values())
    assert [option["value"] for option in keys["llm_provider"]["options"]] == ["openai", "openrouter", "groq"]
    assert "computer" not in json.dumps(list(keys.values()))

    for key, value in {
        "ollama_base_url": "http://169.254.169.254", "custom_llm_base_url": "http://10.0.0.1", "zip_url": "http://x.test/a.zip",
        "openai_image_base_url": "http://10.0.0.1", "nanobanana2_api_base_url": "http://10.0.0.1",
        "openai_tts_base_url": "http://10.0.0.1", "firefox_profile": "/", "dashboard_password": "x" * 20,
        "threads": 64, "whisper_model": "large-v3", "llm_provider": "ollama", "script_sentence_length": 9, "font": "../../x.ttf",
    }.items():
        response = ann.send("PATCH", "/api/settings", {"values": {key: value}})
        assert response.status_code == 400, key
    for value in ("ollama", "chatgpt", "custom"):
        assert ann.send("PATCH", "/api/settings", {"values": {"llm_provider": value}}).status_code == 400
    assert ann.send("PATCH", "/api/settings", {"values": {"llm_provider": "openai", "script_sentence_length": 8}}).status_code == 200


def test_there_is_no_firefox_no_chatgpt_and_no_schedule(app, join, finish):
    ann = join(app)
    channel = add_channel(ann)
    make_short(ann, channel)
    draft = wait_for_jobs(app)[0]["result"]["draft_id"]
    for path in (f"/api/drafts/{draft}/publish", "/api/posts/publish", "/api/schedules", "/api/chatgpt/login", "/api/settings/check"):
        assert ann.post(path, {"confirm": True}).status_code in (404, 405), path
    assert ann.get("/api/profiles").json() == []
    # Posts for X would only be good for publishing them
    assert ann.get("/api/posts").status_code == 404
    assert ann.post("/api/posts/generate", {"account_id": channel}).status_code in (404, 405)
    assert ann.post("/api/accounts/twitter", {"values": {"nickname": "B", "subject": "C"}}).status_code == 404
    assert ann.get("/api/accounts").json()[0]["publish_problem"] == ""


# Limits


def test_shorts_per_day(app, join, finish):
    ann = join(app)
    channel = add_channel(ann)
    for _ in range(3):
        assert make_short(ann, channel).status_code == 200
        wait_for_jobs(app)
    response = make_short(ann, channel)
    assert response.status_code == 429 and "3 Shorts per day" in response.json()["error"]
    assert ann.get("/api/usage").json()["shorts_today"] == 3


def test_a_failed_short_does_not_count_but_not_endlessly(make_app, join, finish):
    app = make_app(shorts_per_day=1)
    ann = join(app)
    channel = add_channel(ann)
    for _ in range(4):
        assert make_short(ann, channel, "broken").status_code == 200
        job = wait_for_jobs(app)[0]
        assert (job["status"], job["error"]) == ("failed", "The Groq API key (Writing) in Settings is wrong.")
    assert ann.get("/api/usage").json()["shorts_today"] == 0
    assert "Too many tries" in make_short(ann, channel).json()["error"]


def test_requests_at_the_same_time_do_not_get_around_the_limits(app, join, finish):
    ann = join(app)
    channel = add_channel(ann)
    dashboard = get_dashboard(app)
    finish.clear()
    # Slow enough that without a lock, all of them would be checked first
    check = dashboard.check_new_short
    dashboard.check_new_short = lambda: (check(), time.sleep(0.05))
    codes = []
    threads = [threading.Thread(target=lambda: codes.append(make_short(ann, channel).status_code)) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(codes) == [200, 200, 429, 429, 429]
    finish.set()
    wait_for_jobs(app)


def test_the_limits_are_checked_again_when_it_is_the_turn(app, join, finish):
    ann = join(app)
    channel = add_channel(ann)
    finish.clear()
    assert [make_short(ann, channel).status_code for _ in range(2)] == [200, 200]
    wait_until(lambda: app.store.get_total("short") == 1)
    app.workspaces.server.used_bytes = 100 * 1024 ** 3
    finish.set()
    second, first = wait_for_jobs(app)
    assert (first["status"], second["status"]) == ("done", "failed")
    assert "no room for more videos" in second["error"] and app.store.get_total("short") == 1


def test_a_reservation_is_one_step(tmp_path):
    store = Store(str(tmp_path / "users.db"))
    results = []
    threads = [
        threading.Thread(target=lambda user=user: results.append(store.reserve(user, "short", 3, 5)))
        for user in "ab" for _ in range(10)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(results) == store.get_total("short") == 5
    assert max(store.get_count(user, "short") for user in "ab") == 3
    store.close()


def test_a_short_that_took_too_long_counts(app, join, finish):
    ann = join(app)
    channel = add_channel(ann)
    make_short(ann, channel, "slow")
    assert wait_for_jobs(app)[0]["status"] == "failed"
    assert ann.get("/api/usage").json()["shorts_today"] == 1


def test_one_user_has_limited_space(make_app, join, finish):
    app = make_app(user_megabytes=1)
    ann = join(app)
    channel = add_channel(ann)
    with open(os.path.join(get_dashboard(app).folder, "output", "large"), "wb") as file:
        file.write(b"0" * 1_100_000)
    assert "no room" in make_short(ann, channel).json()["error"]


def test_only_a_few_may_wait(make_app, join, finish):
    app = make_app(shorts_waiting=2, total_waiting=1, prepare_slots=1)
    ann, bob, cem = (join(app, f"{name}@example.com", f"192.0.2.{i}") for i, name in enumerate(("ann", "bob", "cem")))
    channels = [add_channel(visitor) for visitor in (ann, bob, cem)]
    finish.clear()
    assert [make_short(ann, channels[0]).status_code for _ in range(3)] == [200, 200, 429]
    wait_until(lambda: get_dashboard(app).jobs.running() is not None and app.workspaces.server.prepares.waiting == 0)
    assert make_short(bob, channels[1]).status_code == 200
    wait_until(lambda: app.workspaces.server.prepares.waiting == 1)
    assert make_short(cem, channels[2]).status_code == 503

    job = get_dashboard(app, "bob@example.com").jobs.running()
    wait_until(lambda: get_dashboard(app, "bob@example.com").jobs.running()["message"] == "In the queue, yours is next")
    assert bob.post(f"/api/jobs/{job['id']}/cancel").status_code == 200
    wait_until(lambda: app.workspaces.server.prepares.waiting == 0)
    finish.set()
    wait_for_jobs(app)


def test_a_full_server_makes_nothing_new(make_app, join, finish):
    app = make_app(total_gigabytes=1, shorts_kept=1)
    ann = join(app)
    channel = add_channel(ann)
    app.workspaces.server.used_bytes = 2 * 1024 ** 3
    assert make_short(ann, channel).status_code == 503
    app.workspaces.tidy()
    assert make_short(ann, channel).status_code == 200
    wait_for_jobs(app)
    assert "room for 1 Shorts" in make_short(ann, channel).json()["error"]


def test_channels_are_limited(make_app, join):
    ann = join(make_app(accounts=1))
    add_channel(ann)
    assert ann.post("/api/accounts/youtube", {"values": {"nickname": "B", "subject": "C"}}).status_code == 429


# Tidying up


def test_old_videos_are_deleted_and_unused_dashboards_closed(app, join, finish, monkeypatch):
    ann = join(app)
    channel = add_channel(ann)
    for topic in ("old", "new"):
        make_short(ann, channel, topic)
        wait_for_jobs(app)
    folder = get_dashboard(app).folder
    old = next(draft for draft in ann.get("/api/drafts").json() if draft["title"] == "old")
    path = os.path.join(folder, "output", old["id"], "draft.json")
    then = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
    with open(path, encoding="utf-8") as file:
        content = json.load(file)
    with open(path, "w", encoding="utf-8") as file:
        json.dump({**content, "created": then}, file)

    monkeypatch.setattr(workspace, "IDLE_SECONDS", -1)
    app.workspaces.tidy()
    assert app.workspaces._open == {}
    assert [draft["title"] for draft in ann.get("/api/drafts").json()] == ["new"]


def test_a_dashboard_with_work_stays_open(app, join, finish, monkeypatch):
    ann = join(app)
    channel = add_channel(ann)
    finish.clear()
    make_short(ann, channel)
    monkeypatch.setattr(workspace, "IDLE_SECONDS", -1)
    app.workspaces.tidy()
    assert len(app.workspaces._open) == 1
    finish.set()
    wait_for_jobs(app)


def test_deleting_the_account(app, join, finish):
    ann = join(app)
    channel = add_channel(ann)
    make_short(ann, channel)
    wait_for_jobs(app)
    folder = get_dashboard(app).folder
    assert os.stat(folder).st_mode & 0o777 == 0o700
    assert os.stat(os.path.join(folder, "config.json")).st_mode & 0o777 == 0o600

    for expected in (403, 403, 403, 403, 403, 429):
        assert ann.post("/api/user/delete", {"password": "wrong password"}).status_code == expected
    app.workspaces.server.rates.__init__()
    assert os.path.isdir(folder)
    assert ann.post("/api/user/delete", {"password": PASSWORD}).status_code == 200
    assert not os.path.exists(folder)
    assert ann.get("/api/drafts").status_code == 401
    assert app.store.list_users() == []
    # The limits of the day stay
    ann = join(app)
    assert ann.get("/api/usage").json()["shorts_today"] == 1
    assert ann.get("/api/drafts").json() == []


def test_a_blocked_user_is_out(app, join):
    ann = join(app)
    app.store.set_blocked(app.store.find_user("ann@example.com")["id"], True)
    assert ann.get("/api/drafts").status_code == 401
    assert "blocked" in ann.post("/api/login", {"email": "ann@example.com", "password": PASSWORD}).json()["error"]


def test_passwords_and_tokens_are_not_in_the_database(tmp_path):
    store = Store(str(tmp_path / "users.db"))
    token = store.create_link("ann@example.com")
    user_id, is_new = store.use_link(token, PASSWORD, 10)
    session = store.create_session(user_id)
    assert is_new and store.get_session_user(session) == user_id
    unused = store.create_link("ann@example.com")
    store.close()
    content = b"".join(path.read_bytes() for path in tmp_path.iterdir())
    for secret in (token, unused, session, PASSWORD):
        assert secret.encode() not in content
    assert os.stat(tmp_path / "users.db").st_mode & 0o777 == 0o600


def test_an_old_link_does_not_work(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "users.db"))
    token = store.create_link(clean_email("ann@example.com"))
    now = time.time()
    monkeypatch.setattr("hosted.store.time.time", lambda: now + 3601)
    with pytest.raises(StoreError, match="too old"):
        store.use_link(token, PASSWORD, 10)
    store.close()


# The queue and the worker


def test_slots_keep_the_order():
    slots, order, seen = Slots(1), [], []

    def work(name):
        with slots.take(lambda ahead: seen.append((name, ahead))):
            order.append(name)

    with slots.take(lambda _: None):
        threads = []
        for name in "abc":
            threads.append(threading.Thread(target=work, args=(name,)))
            threads[-1].start()
            wait_until(lambda: slots.waiting == len(threads))
        wait_until(lambda: ("c", 2) in seen)
    for thread in threads:
        thread.join(5)
    assert order == ["a", "b", "c"]


def is_running(pid):
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as file:
            return " Z " not in file.read()
    except (FileNotFoundError, ProcessLookupError):
        return False


WORKER = """
import json, os, subprocess, sys, time
task = json.loads(sys.stdin.readline())
def send(message): print(json.dumps(message), flush=True)
"""


def run_code(tmp_path, monkeypatch, code, report=lambda *_: None, minutes=1, **options):
    monkeypatch.setattr(render, "COMMAND", (sys.executable, "-c", WORKER + code))
    monkeypatch.setattr(render, "STOP_SECONDS", 1)
    for name in (".mp", "output"):
        (tmp_path / name).mkdir(exist_ok=True)
    return run_worker(str(tmp_path), {"kind": "short", "cores": 1}, report, minutes, **options)


def test_a_worker_does_not_get_the_secrets_of_the_server(tmp_path, monkeypatch):
    monkeypatch.setenv("MPV2_SMTP_PASSWORD", "secret")
    seen = run_code(tmp_path, monkeypatch, "send({'result': dict(os.environ)})")
    assert seen["MPV2_DATA_DIR"] == str(tmp_path) and seen["MPV2_HOSTED"] == "1" and seen["PYTHONPATH"] == SRC_DIR
    assert "secret" not in str(seen)


def test_the_messages_of_a_worker(tmp_path, monkeypatch, capsys):
    reports = []
    result = run_code(tmp_path, monkeypatch, "send({'progress': ['voice', 0.5, 'Hi']}); send({'result': {'a': 1}})",
                      lambda *report: reports.append(report))
    assert result == {"a": 1} and reports == [("voice", 0.5, "Hi")]
    with pytest.raises(WorkError, match="^No key$"):
        run_code(tmp_path, monkeypatch, "send({'error': 'No key'})")
    with pytest.raises(WorkError, match="on our side"):
        run_code(tmp_path, monkeypatch, "raise SystemExit('crashed at /secret/place')")
    assert "/secret/place" in capsys.readouterr().err


def test_a_worker_waits_for_its_turn_to_render(tmp_path, monkeypatch):
    code = "send({'ready': True}); send({'result': {'answer': sys.stdin.readline()}})"
    calls = []
    result = run_code(tmp_path, monkeypatch, code, on_ready=lambda: calls.append(1) or 1)
    assert result == {"answer": "go\n"} and calls == [1]
    with pytest.raises(WorkTimeout):
        run_code(tmp_path, monkeypatch, "send({'ready': True}); time.sleep(60)", on_ready=lambda: 0.01)


def test_errors_do_not_show_where_the_files_are(tmp_path, monkeypatch):
    code = "send({'error': f\"No space for {os.environ['MPV2_DATA_DIR']}/output/x.mp4\"})"
    with pytest.raises(WorkError, match="^No space for output/x.mp4$"):
        run_code(tmp_path, monkeypatch, code)


def test_a_cancelled_or_slow_worker_ends_with_its_children(tmp_path, monkeypatch):
    code = """
child = subprocess.Popen(["sleep", "60"])
open(os.path.join(os.environ["MPV2_DATA_DIR"], ".mp", "1-left.png"), "w").close()
os.mkdir(os.path.join(os.environ["MPV2_DATA_DIR"], "output", ".new-x"))
send({"progress": ["render", 0.1, str(child.pid)]})
time.sleep(60)
"""
    pids = []

    def cancel(stage, fraction, message):
        pids.append(int(message))
        raise JobCancelled()

    with pytest.raises(JobCancelled):
        run_code(tmp_path, monkeypatch, code, cancel)
    with pytest.raises(WorkError, match="too long"):
        run_code(tmp_path, monkeypatch, code, lambda *report: pids.append(int(report[2])), minutes=0.02)
    for pid in set(pids):
        wait_until(lambda pid=pid: not is_running(pid))
    assert os.listdir(tmp_path / ".mp") == [] and os.listdir(tmp_path / "output") == []


def test_the_real_worker_explains_a_missing_key(app, join):
    ann = join(app)
    channel = add_channel(ann)
    make_short(ann, channel)
    for _ in range(600):
        job = get_dashboard(app).jobs.snapshot()[0]
        if job["finished"]:
            break
        time.sleep(0.1)
    assert job["status"] == "failed"
    assert job["error"] == (
        "Images cannot be generated. Pexels API key (Images) is not configured. "
        "Get a free key at https://www.pexels.com/api/ and set it in Settings."
    )


# Texts and images that the operator pays for


@pytest.fixture
def included(monkeypatch):
    monkeypatch.setenv("MPV2_HOSTED", "1")
    monkeypatch.setenv("MPV2_OPENROUTER_API_KEY", "sk-or-of-the-operator")
    monkeypatch.setenv("MPV2_PEXELS_API_KEY", "pexels-of-the-operator")


def test_nobody_needs_keys_if_the_operator_pays(included, app, join, monkeypatch):
    ann = join(app)
    folder = get_dashboard(app).folder
    # Somebody who signed up when users still had their own keys
    with open(os.path.join(folder, "config.json"), "w", encoding="utf-8") as file:
        json.dump({"llm_provider": "groq", "groq_api_key": "gsk-of-ann", "image_provider": "gemini",
                   "openrouter_api_key": "sk-of-ann", "openrouter_model": "expensive/model",
                   "tts_provider": "openai", "stt_provider": "third_party_assemblyai", "caption_style": "clean"}, file)
    with use_data_dir(folder):
        assert (config.get_llm_provider(), config.get_openrouter_api_key()) == ("openrouter", "sk-or-of-the-operator")
        assert config.get_llm_model() == config.DEFAULTS["openrouter_model"]
        assert (config.get_image_provider(), config.get_pexels_api_key()) == ("pexels", "pexels-of-the-operator")
        assert (config.get_tts_provider(), config.get_stt_provider()) == ("auto", "local_whisper")
        assert config.get_groq_api_key() == "" and config.get_caption_style() == "clean"
        monkeypatch.setenv("MPV2_OPENROUTER_MODEL", "maker/model")
        assert config.get_llm_model() == "maker/model"

    text = ann.get("/api/settings").text
    keys = {entry["key"]: entry for group in ann.get("/api/settings").json()["groups"] for entry in group["fields"]}
    assert set(keys) == {"script_sentence_length", "tts_provider", "tts_voice", "edge_tts_voice", "caption_style", "font"}
    assert keys["tts_provider"]["value"] == "auto" and "openai" not in text and "of-the-operator" not in text
    for key in ("openrouter_model", "openrouter_api_key", "llm_provider"):
        assert ann.send("PATCH", "/api/settings", {"values": {key: "x"}}).status_code == 400
    assert ann.send("PATCH", "/api/settings", {"values": {"tts_provider": "edge"}}).status_code == 200
    assert ann.get("/api/models").status_code == 404
    assert ann.get("/api/session").json()["hosted"]["is_included"]


START = {"subject": "Cats", "language": "English", "persona": "Dry"}


@pytest.fixture
def press(monkeypatch):
    """Finds ideas and makes previews without any service. "broken" fails."""
    tasks = []

    def run(data_dir, task, report, minutes):
        tasks.append(task)
        if task.get("topic") == "broken":
            raise WorkError("It failed.")
        if task["kind"] == "start":
            return {"name": "Purr Review", "topics": ["Why cats purr"]}
        folder = os.path.join(data_dir, "preview")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "0123abcd-0.jpg"), "wb") as file:
            file.write(b"photo")
        with open(os.path.join(folder, "preview.json"), "w", encoding="utf-8") as file:
            json.dump({"id": "0123abcd", "is_ready": True, "account_id": task["account_id"], "topic": task["topic"],
                       "scenes": [{"narration": "Cats purr.", "image": "0123abcd-0.jpg", "start": 0, "end": 1}],
                       "credits": [], "voice": "", "loudness": [], "words": []}, file)
        return {"preview_id": "0123abcd"}

    monkeypatch.setattr(start, "run_worker", run)
    run.tasks = tasks
    return run


def preview(visitor, topic="Why cats purr", **values):
    response = visitor.post("/api/start/preview", {**START, "name": "Purr Review", "topic": topic, **values})
    if response.status_code == 200:
        return wait_for_job(visitor, response.json()["id"])
    return response


def wait_for_job(visitor, job_id):
    app, email = visitor.client.app, visitor.get("/api/session").json()["hosted"]["email"]
    return next(job for job in wait_for_jobs(app, email) if job["id"] == job_id)


def test_a_preview_before_anybody_pays(included, app, join, press):
    ann, bob = join(app), join(app, "bob@example.com", "192.0.2.2")
    assert ann.get("/start").status_code == 200
    assert ann.get("/api/start").json() == {"preview": None, "account": None, "previews_left": 3}

    ideas = wait_for_job(ann, ann.post("/api/start/ideas", START).json()["id"])
    assert ideas["result"] == {"name": "Purr Review", "topics": ["Why cats purr"]}
    assert preview(ann, topic="Why  cats purr")["status"] == "done"
    found = ann.get("/api/start").json()
    assert found["preview"]["topic"] == "Why cats purr" and found["previews_left"] == 2
    assert (found["account"]["nickname"], found["account"]["persona"]) == ("Purr Review", "Dry")
    with use_data_dir(get_dashboard(app).folder):
        # The voice they have heard
        assert config.get_tts_provider() == "edge"
    assert ann.get("/api/start/files/0123abcd-0.jpg").content == b"photo"
    for name in ("preview.json", "0123abcd-1.jpg", "..%2Fconfig.json"):
        assert ann.get(f"/api/start/files/{name}").status_code == 404
    # Nobody else sees it
    assert bob.get("/api/start").json()["preview"] is None
    assert bob.get("/api/start/files/0123abcd-0.jpg").status_code == 404
    assert Visitor(app).get("/api/start").status_code == 401

    # Another topic changes the channel, it does not add one
    preview(ann, topic="Why cats sleep", name="Nap Review", account_id=found["account"]["id"])
    accounts = ann.get("/api/accounts").json()
    assert "Nap Review" in json.dumps(accounts) and "Purr Review" not in json.dumps(accounts)


def test_the_limits_of_previews(included, make_app, join, press):
    app = make_app(previews_per_day=2, total_previews_per_day=3)
    ann, bob = join(app), join(app, "bob@example.com", "192.0.2.2")
    assert preview(ann, topic="broken")["error"] == "It failed."
    assert ann.get("/api/start").json()["previews_left"] == 2
    assert preview(ann)["status"] == preview(ann)["status"] == "done"
    refused = preview(ann)
    assert refused.status_code == 429 and "2 free previews" in refused.text
    assert preview(bob)["status"] == "done"
    refused = preview(bob)
    assert refused.status_code == 503 and "tomorrow" in refused.text
    assert bob.get("/api/start").json()["previews_left"] == 0
    assert preview(bob, topic="  ").status_code == 400


def test_everybody_together_gets_a_few_previews_per_hour(included, make_app, join, press):
    app = make_app(total_previews_per_hour=1)
    ann = join(app)
    assert preview(ann)["status"] == "done"
    assert preview(ann).status_code == 503
    # Six ideas for every preview
    for _ in range(6):
        wait_for_job(ann, ann.post("/api/start/ideas", START).json()["id"])
    assert ann.post("/api/start/ideas", START).status_code == 503


def test_there_are_no_previews_with_the_keys_of_users(app, join, press):
    ann = join(app)
    assert preview(ann).status_code == 404 and ann.post("/api/start/ideas", START).status_code == 404
    assert ann.get("/api/start").json()["previews_left"] == 0 and not press.tasks


def test_texts_are_sent_compressed_and_videos_are_not(app):
    visitor = Visitor(app)
    assert visitor.get("/js/app.js", **{"Accept-Encoding": "gzip"}).headers["content-encoding"] == "gzip"
    assert visitor.get("/landing/js/start.js", **{"Accept-Encoding": "gzip"}).headers["content-encoding"] == "gzip"
    assert "content-encoding" not in visitor.get("/landing/media/voices/german.mp3", **{"Accept-Encoding": "gzip"}).headers


def test_the_keys_of_the_operator_need_the_right_names(app, join, monkeypatch, included):
    monkeypatch.delenv("MPV2_PEXELS_API_KEY")
    ann = join(app)
    with use_data_dir(get_dashboard(app).folder):
        assert config.get_openrouter_api_key() == "" and config.get_llm_provider() == "groq"
    assert not ann.get("/api/session").json()["hosted"]["is_included"]
    monkeypatch.delenv("MPV2_HOSTED")
    monkeypatch.setenv("MPV2_PEXELS_API_KEY", "x")
    assert config.get_included_services() == {}


def test_the_worker_gets_the_keys_but_its_errors_stay_on_the_server(included, tmp_path, monkeypatch, capfd):
    code = ("import os, json; print(json.dumps({'error': 'OpenRouter: HTTP 402 ' + os.environ['MPV2_OPENROUTER_API_KEY']"
            " + str('MPV2_SMTP_PASSWORD' in os.environ)}))")
    monkeypatch.setenv("MPV2_SMTP_PASSWORD", "secret")
    with pytest.raises(WorkError) as caught:
        run_code(tmp_path, monkeypatch, code)
    assert str(caught.value) == render.FAILED_MESSAGE
    log = capfd.readouterr().err
    assert "OpenRouter: HTTP 402 [hidden]False" in log and "of-the-operator" not in log


def test_the_first_page_only_talks_about_keys_if_they_are_needed(app, monkeypatch, inbox, make_app):
    text = Visitor(app).get("/").text
    assert "own keys for texts" in text and "Your keys are saved" in text and "photographers" not in text
    monkeypatch.setenv("MPV2_OPENROUTER_API_KEY", "a-long-key")
    monkeypatch.setenv("MPV2_PEXELS_API_KEY", "another-key")
    text = Visitor(make_app()).get("/").text
    assert "Scripts, pictures and voices are included." in text and "photographers on" in text
    assert "keys" not in text and "Groq" not in text and "Gemini" not in text


# The settings of the operator


def test_limits_come_from_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("MPV2_PUBLIC_URL", "https://mp.example.com/")
    monkeypatch.setenv("MPV2_HOSTED_DATA", str(tmp_path))
    monkeypatch.setenv("MPV2_SHORTS_PER_DAY", "7")
    limits = load_limits()
    assert (limits.public_url, limits.host, limits.shorts_per_day, limits.render_slots) == (URL, "mp.example.com", 7, 1)

    for name, value in (("MPV2_PUBLIC_URL", "http://mp.example.com"), ("MPV2_PUBLIC_URL", ""), ("MPV2_PUBLIC_URL", f"{URL}/path"),
                        ("MPV2_HOSTED_DATA", "data"), ("MPV2_SHORTS_PER_DAY", "0"), ("MPV2_SHORTS_PER_DAY", "many")):
        with monkeypatch.context() as patch:
            patch.setenv(name, value)
            with pytest.raises(LimitsError, match=name):
                load_limits()


def test_the_keys_have_to_be_complete(monkeypatch, tmp_path, included):
    monkeypatch.setenv("MPV2_PUBLIC_URL", URL)
    monkeypatch.setenv("MPV2_HOSTED_DATA", str(tmp_path))
    load_limits()
    monkeypatch.setenv("MPV2_PEXELS_API_KEY", " ")
    with pytest.raises(LimitsError, match="MPV2_PEXELS_API_KEY"):
        load_limits()


def test_the_mail_account_has_to_be_complete(monkeypatch):
    for name in ("HOST", "USERNAME", "PASSWORD", "PORT", "SENDER"):
        monkeypatch.delenv(f"MPV2_SMTP_{name}", raising=False)
    monkeypatch.setenv("MPV2_SMTP_HOST", "mail.example.com")
    with pytest.raises(MailError, match="MPV2_SMTP_USERNAME, MPV2_SMTP_PASSWORD"):
        Mailer.from_environment()
