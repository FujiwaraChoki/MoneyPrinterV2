"""The hosted version in a real headless Firefox, from signing up to deleting the account."""
import os
import threading

import pytest
import uvicorn

from selenium.webdriver.common.keys import Keys

from test_hosted import PASSWORD, Inbox, finish, included, press  # noqa: F401
from test_hosted_billing import shop  # noqa: F401
from test_web_browser import Page, firefox  # noqa: F401
from test_web_support import write_thumbnail

import drafts
import web.server

from cache import get_accounts
from config import use_data_dir
from hosted.billing import StripeSettings
from hosted.limits import Limits
from hosted.server import HostedApp


@pytest.fixture
def site(tmp_path, monkeypatch, firefox, finish):  # noqa: F811
    monkeypatch.setenv("MPV2_HOSTED", "1")
    monkeypatch.delenv("MPV2_DATA_DIR", raising=False)
    monkeypatch.setattr(drafts, "_create_thumbnail", write_thumbnail)
    listener = web.server._open_socket("127.0.0.1", 0)
    url = f"http://127.0.0.1:{listener.getsockname()[1]}"
    inbox = Inbox()
    app = HostedApp(Limits(public_url=url, data_dir=str(tmp_path / "data"), free_gigabytes=0, contact="hi@example.com"), inbox)
    server = web.server._Server(uvicorn.Config(app, log_level="warning", timeout_graceful_shutdown=1, lifespan="off"))
    app.workspaces.is_stopping = lambda: server.should_exit
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    page = Page(firefox, url)
    page.app, page.inbox = app, inbox
    firefox.delete_all_cookies()
    yield page
    assert not page.firefox.execute_script("return window.violations || []")
    # Close the stream of events
    firefox.get("about:blank")
    server.should_exit = True
    thread.join(5)
    listener.close()
    app.workspaces.close_all(5)
    app.store.close()


def test_from_signing_up_to_leaving(site):
    site.firefox.get("about:blank")
    site.firefox.get(site.url)
    site.wait_for("h1", "Type a topic. Print a Short.")
    site.field("Topic").send_keys("Why cats purr")
    site.click("Print it", "button")
    site.wait_for("h1", "Turn a topic into a Short")
    assert "Why cats purr" in site.find("main")[0].text
    site.field("Email address").send_keys("ann@example.com")
    site.click("Sign up", "button")
    site.wait_for("h1", "Check your inbox")

    link = next(word for word in site.inbox.mails[-1][2].split() if word.startswith(site.url))
    site.firefox.get(link)
    site.field("Password").send_keys(PASSWORD)
    site.click("Save and continue")
    site.wait_for("h1", "Make your first Short")
    # The link must not stay in the address bar
    assert site.firefox.current_url.endswith("#/home")
    nav = site.find("nav")[0].text
    assert "Schedules" not in nav and "Posts" not in nav and "Accounts" not in nav and "Channels" in nav
    text = site.find("main")[0].text
    assert "ChatGPT" not in text and "terminal" not in text and "Firefox" not in text

    site.click("Enter a key", "a")
    site.wait_for("h1", "Settings")
    text = site.find("main")[0].text
    assert "ann@example.com" in text and "0 of 3 Shorts made today" in site.wait_for("section", "0 of 3 Shorts made today").text
    assert "Check setup" not in text and "ChatGPT" not in text and "Ollama" not in text

    site.open("accounts")
    site.click("Add a channel", "main button")
    dialog = site.wait_for("dialog", "What is the channel about?")
    assert "Firefox" not in dialog.text and "Channel ID" not in dialog.text and "publish" not in dialog.text
    site.field("Name").send_keys("Cats daily")
    site.field("What is the channel about?").send_keys("Cats")
    site.click("", "dialog button[type=submit]")
    site.wait_for("h3", "Cats daily")

    site.open("new")
    topic = site.wait_for(".composer textarea")
    assert topic.get_attribute("value") == "Why cats purr"
    topic.clear()
    topic.send_keys("Why cats sleep")
    site.click("", ".composer .button-primary")
    site.wait_for(".result-title", "Why cats sleep")
    site.click("Review the Short")
    site.wait_for("h2", "Ready to download")
    assert site.find("a", "Download the video") and not site.find("button", "Publish")
    assert "YouTube" not in site.find("main")[0].text
    site.wait_for("p", "Deleted here on")

    user = site.app.store.find_user("ann@example.com")
    folder = site.app.workspaces.server.get_folder(user["id"])
    site.open("settings")
    site.click("Delete account")
    site.wait_for("dialog", "Delete your account?")
    site.field("Your password").send_keys(PASSWORD)
    site.click("Delete everything")
    site.wait_for("h1", "Turn a topic into a Short")
    assert not os.path.exists(folder)


def test_nothing_asks_for_keys_if_the_operator_pays(included, press, request):  # noqa: F811
    site = request.getfixturevalue("site")
    site.open("signup")
    assert "are included" in site.wait_for("main", "Free, up to 3 Shorts per day.").text
    site.field("Email address").send_keys("ann@example.com")
    site.click("Sign up", "button")
    site.wait_for("h1", "Check your inbox")
    site.firefox.get(next(word for word in site.inbox.mails[-1][2].split() if word.startswith(site.url)))
    site.field("Password").send_keys(PASSWORD)
    site.click("Save and continue")

    # The first steps come by themselves
    site.wait_for("h1", "What is your channel about?")
    site.click("Skip", "button")
    site.wait_for("h1", "Make your first Short")
    texts = [site.find("main")[0].text]
    site.open("accounts")
    site.wait_for("h2", "No channels yet")
    texts.append(site.find("main")[0].text)
    site.open("settings")
    site.wait_for("h2", "Voice")
    texts.append(site.find("main")[0].text)
    # Not in this version, also not by its address
    site.open("posts")
    site.wait_for("h1", "Make your first Short")
    site.open("about")
    site.wait_for("h2", "Your Shorts")
    texts.append(site.find("main")[0].text)
    for text in texts:
        assert not [word for word in (" key", "Groq", "publish", "Publish") if word in text], text

    # From the first question to the finished video
    site.open("home")
    site.click("Start the press", "a")
    site.wait_for("h1", "What is your channel about?")
    site.wait_for("textarea.big").send_keys("Cats", Keys.ENTER)
    site.wait_for("h1", "Which language does it speak?")
    site.click("Hallo", ".greetings label")
    site.click("Speak German", "button")
    site.wait_for("h1", "How should it sound?")
    site.click("Dry wit", ".tones label")
    site.click("Next", "button")
    site.wait_for("h1", "print first?")
    assert site.wait_for("input.name").get_attribute("value") == "Purr Review"
    site.wait_for(".idea")
    site.wait_for(".own input").send_keys("Why cats sleep", Keys.ENTER)
    site.wait_for("h1", "Why cats sleep")
    assert press.tasks[0]["language"] == "German"
    folder = site.app.workspaces.server.get_folder(site.app.store.find_user("ann@example.com")["id"])
    with use_data_dir(folder):
        (channel,) = get_accounts("youtube")
    assert (channel["nickname"], channel["language"]) == ("Purr Review", "German") and "Deadpan" in channel["persona"]
    assert press.tasks[1]["topic"] == "Why cats sleep"

    # It is still there after a reload, and becomes the Short
    site.firefox.refresh()
    site.wait_for("h1", "Why cats sleep")
    site.click("Print the video", "button")
    site.wait_for("a", "Download the video")
    site.click("Open it in the app", "a")
    site.wait_for("h2", "Ready to download")
    assert not site.firefox.execute_script("return window.violations || []")


def test_logging_in_with_a_wrong_password(site):
    site.open("login")
    site.field("Email address").send_keys("ann@example.com")
    site.field("Password").send_keys("wrong password")
    site.click("Log in", "button")
    assert site.wait_for(".form-error").text
    site.click("What is stored")
    site.wait_for("h1", "What is stored")
    site.click("Back")
    site.wait_for("h1", "Type a topic. Print a Short.")


def test_the_first_page_fits_and_runs_without_errors(site):
    site.firefox.set_window_size(1400, 900)
    site.firefox.get("about:blank")
    site.firefox.get(site.url)
    run = site.firefox.execute_script
    run("window.violations = []; document.addEventListener('securitypolicyviolation',"
        " (event) => window.violations.push(event.violatedDirective + event.blockedURI));")
    # With WebGL the press starts, without it the page stays as it is
    site.wait(lambda: run("return /is-(printing|flat)/.test(document.documentElement.className)"))
    for part in range(0, 15):
        run("scrollTo(0, arguments[0] * innerHeight)", part)
        assert run("return document.documentElement.scrollWidth <= innerWidth")
    site.wait_for(".facts dt", "What does it cost?")
    assert run("return [...document.images].every((image) => image.naturalWidth > 0)")
    # What the operator allows, not what is written in the page
    assert run("return document.querySelector('[data-contact]').href") == "mailto:hi@example.com"


def test_old_links_still_open_the_app(site):
    site.firefox.get("about:blank")
    site.firefox.get(f"{site.url}/#/about")
    site.wait_for("h1", "What is stored")
    assert "/app#/about" in site.firefox.current_url


def test_subscribing(shop, monkeypatch, request):  # noqa: F811
    original = HostedApp.__init__
    stripe = StripeSettings("price_1", "sk_test_1", "whsec_test")
    monkeypatch.setattr(HostedApp, "__init__", lambda self, limits, mailer: original(self, limits, mailer, None, stripe))
    site = request.getfixturevalue("site")
    site.app.workspaces.tidy()
    # Stripe sends people back right away
    shop.checkout_url = f"{site.url}/app#/plan/paid"

    site.open("signup")
    assert "$29 a month for 60 Shorts" in site.wait_for("main", "The account is free").text
    site.field("Email address").send_keys("ann@example.com")
    site.click("Sign up", "button")
    site.wait_for("h1", "Check your inbox")
    site.firefox.get(next(word for word in site.inbox.mails[-1][2].split() if word.startswith(site.url)))
    site.field("Password").send_keys(PASSWORD)
    site.click("Save and continue")
    site.click("See what you get", "a")
    site.wait_for("h1", "$29 a month for 60 Shorts")
    site.click("Subscribe", "button")
    site.wait_for("h1", "First, describe your channel")

    site.open("plan")
    site.wait_for("p", "0 of 60 Shorts made this month. It renews on")
    site.wait_for("button", "Card, invoices and cancelling")
