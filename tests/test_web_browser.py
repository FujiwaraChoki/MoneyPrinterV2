"""The dashboard in a real headless Firefox, with stand-ins for generating and publishing."""
import threading
import time

from urllib.parse import parse_qs, urlsplit

import pytest

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.firefox.options import Options
from selenium.webdriver.support.ui import WebDriverWait

from automation_project import use_fake_twitter, use_fake_youtube
from test_web_support import make_draft, running_server, use_project

import cache
import chatgpt
import config
import drafts
import pipeline

from web import settings
from web.server import Dashboard

HOSTILE = "<img src=x onerror=\"document.body.dataset.hacked=1\"><b>Cats</b>"


@pytest.fixture(scope="module")
def firefox():
    options = Options()
    # A Firefox in PATH may be a different one than the user has
    options.browser_version = "stable"
    options.add_argument("-headless")
    # Selenium reads no text from a page that is still fading in
    options.set_preference("ui.prefersReducedMotion", 1)
    browser = webdriver.Firefox(options=options)
    browser.set_window_size(1300, 900)
    yield browser
    browser.quit()


class Page:
    """Uses the page like a person would."""

    def __init__(self, firefox, url):
        self.firefox = firefox
        self.url = url

    def open(self, path=""):
        self.firefox.get("about:blank")
        self.firefox.get(f"{self.url}/#/{path}")
        self.wait_for("main h1")
        self.firefox.execute_script(
            "window.violations = []; document.addEventListener('securitypolicyviolation',"
            " (event) => window.violations.push(event.violatedDirective));"
        )

    def wait(self, condition):
        return WebDriverWait(self.firefox, 6, 0.05).until(lambda _: condition())

    def find(self, selector, text=""):
        """The visible elements that contain a text."""
        script = """
            return [...document.querySelectorAll(arguments[0])]
                .filter((element) => element.checkVisibility() && element.innerText.includes(arguments[1]))
        """
        return self.firefox.execute_script(script, selector, text)

    def wait_for(self, selector, text=""):
        return self.wait(lambda: self.find(selector, text))[0]

    def click(self, text, selector="button, a"):
        self.wait_for(selector, text).click()

    def field(self, label):
        control = self.wait_for("label", label).get_attribute("for")
        return self.firefox.find_element(By.ID, control)


@pytest.fixture
def page(tmp_path, monkeypatch, firefox):
    use_project(monkeypatch, tmp_path)
    monkeypatch.setattr(drafts, "_create_thumbnail", lambda *_: None)
    dashboard = Dashboard()
    with running_server(dashboard) as url:
        page = Page(firefox, url)
        page.dashboard = dashboard
        page.folder = tmp_path
        yield page
        assert firefox.execute_script("return window.violations") == []
        firefox.get("about:blank")
    assert dashboard.jobs.close(5)


def test_a_draft_is_edited_and_published(page, monkeypatch):
    youtube = use_fake_youtube(monkeypatch)
    draft = make_draft(page.folder, title="Cats", script=HOSTILE)
    # Written by a language model, so it can be anything
    path = page.folder / "output" / draft["id"] / "draft.json"
    path.write_text(path.read_text().replace('"Cats"', '"%s"' % HOSTILE.replace('"', '\\"')))

    page.open()
    page.click("Cats", ".draft-card")
    assert page.wait_for("h1", "Cats").text == HOSTILE
    assert page.wait_for(".script p").text == HOSTILE
    assert not page.firefox.execute_script("return document.body.dataset.hacked")

    title = page.field("Title")
    title.clear()
    title.send_keys("x" * 101)
    assert page.wait_for(".counter.is-over").text == "101 / 100"
    title.clear()
    title.send_keys("Better cats")

    page.click("Publish to YouTube")
    page.wait_for("dialog", "Publish as unlisted?").send_keys(Keys.ESCAPE)
    page.wait(lambda: not page.find("dialog"))
    assert youtube.instances == []

    page.click("Private", ".choice")
    page.click("Publish to YouTube")
    page.wait_for("dialog", "Only you can watch it.")
    page.click("Publish now")

    page.wait_for("h2", "Published")
    # In one step, the page may be drawn again after each one
    page.wait_for('a[href="https://www.youtube.com/watch?v=abc"]', "Open on YouTube")
    assert (youtube.instances[-1].visibility, youtube.instances[-1].metadata["title"]) == ("private", "Better cats")


def test_a_short_is_made_watched_and_cancelled(page, monkeypatch):
    go_on = threading.Event()

    def create_short(account_id, topic=None, on_progress=None):
        # Often enough to catch buttons that are replaced while somebody clicks
        for number in range(2000):
            on_progress("images", (number % 100) / 100, f"{number} of 2000 images")
            if go_on.wait(0.005):
                break
        return make_draft(page.folder, title="Finished cats")

    monkeypatch.setattr(pipeline, "create_short", create_short)
    page.open("new")

    page.click("Make the Short")
    assert "Enter a topic" in page.wait_for(".form-error").text
    page.field("Topic").send_keys("Cats in space")
    page.click("Make the Short")
    page.wait_for(".stage-topic", "Cats in space")
    page.wait_for(".is-now", "Images")

    # Progress belongs to the server, not to the page
    page.open("new")
    page.wait_for(".stage-topic", "Cats in space")
    page.click("Cancel", ".stage button")
    page.wait_for(".stage h2", "Cancelled")
    assert drafts.list_drafts() == []

    go_on.set()
    page.click("Surprise me", ".choice")
    page.click("Make the Short")
    page.click("Review the Short")
    page.wait_for("h1", "Finished cats")


def test_a_failed_short_can_be_tried_again(page, monkeypatch):
    topics = []

    def create_short(account_id, topic=None, on_progress=None):
        topics.append((account_id, topic))
        if len(topics) < 3:
            raise RuntimeError("Gemini says: 429 Too Many Requests")
        return make_draft(page.folder, title="Finished cats")

    monkeypatch.setattr(pipeline, "create_short", create_short)
    page.open("new")
    page.field("Topic").send_keys("Cats in space")
    page.click("Make the Short")

    page.wait_for(".problem-topic", "Cats in space")
    page.click("Try again")
    page.wait(lambda: len(topics) == 2)
    page.wait_for(".stage .problem", "429")
    page.wait(lambda: not page.dashboard.jobs.running())
    page.click("Try again")

    page.wait_for("a", "Review the Short")
    assert topics == [("yt-1", "Cats in space")] * 3


def test_a_draft_that_crashed_elsewhere_can_be_used_again(page, monkeypatch):
    youtube = use_fake_youtube(monkeypatch)
    draft = make_draft(page.folder)
    page.open(f"drafts/{draft['id']}")
    page.wait_for("button", "Publish to YouTube")
    # Another window starts to publish it and is killed
    drafts.update_draft(draft["id"], status="publishing")

    page.click("Publish to YouTube")
    page.click("Publish now")

    page.wait_for(".publish .problem", "may be online already")
    assert youtube.instances == []
    page.open()
    page.wait_for(".draft-card .tag", "Look at this")


def test_an_account_without_a_firefox_profile_can_be_added(page):
    page.open("accounts")
    page.click("Add an account")
    page.click("Continue")
    page.field("Name").send_keys("Space")
    page.field("What is the channel about?").send_keys("Planets")
    page.field("Firefox profile").send_keys("None")
    page.click("Add the account", "dialog button")

    page.wait_for(".rows li .row-note", "Pick one to publish")
    account = cache.get_accounts("youtube")[-1]
    assert (account["nickname"], "firefox_profile" in account) == ("Space", False)


@pytest.mark.parametrize("size", [(1600, 900), (390, 844)])
def test_the_bar_with_unsaved_changes_does_not_cover_the_field(page, size):
    page.firefox.set_window_size(*size)
    try:
        page.open("settings")
        for label in ("Sentences per script", "Language of posts for X", "Email subject"):
            field = page.field(label)
            # At the very bottom of the window, above the navigation of a phone
            page.firefox.execute_script(
                "const nav = document.querySelector('.nav').getBoundingClientRect();"
                "const end = nav.top > 100 ? nav.top : innerHeight;"
                "scrollBy(0, arguments[0].getBoundingClientRect().bottom - end + 4); arguments[0].focus({preventScroll: true})",
                field,
            )
            page.firefox.switch_to.active_element.send_keys("1")
            bar = page.wait_for(".save-bar", "unsaved change")
            overlap = page.firefox.execute_script(
                "return arguments[0].getBoundingClientRect().bottom - arguments[1].getBoundingClientRect().top", field, bar
            )
            assert overlap <= 0, label
            page.click("Discard")
    finally:
        page.firefox.set_window_size(1300, 900)


def test_the_setup_check_leads_to_the_setting(page, monkeypatch, tmp_path):
    script = tmp_path / "preflight.py"
    script.write_text("print('[FAIL] nanobanana2_api_key is not configured. Set it in config.json.')")
    monkeypatch.setattr(settings, "PREFLIGHT_SCRIPT", str(script))
    page.open("settings")

    page.click("Check setup")
    page.wait_for(".check li", "Gemini API key (Images) is not configured. Set it below.")
    page.click("Go to the setting")

    assert page.firefox.switch_to.active_element == page.field("Gemini API key")


def test_the_time_of_a_schedule_is_not_cut_off(page):
    page.firefox.set_window_size(390, 844)
    try:
        page.open("schedules")
        page.click("Add a schedule")
        widths = page.firefox.execute_script("""
            const input = document.querySelector('.time input'), style = getComputedStyle(input);
            const canvas = document.createElement('canvas').getContext('2d');
            canvas.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
            const inner = input.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
            return [inner, canvas.measureText('10:00 AM').width, parseFloat(style.fontSize)];
        """)
        # The spaces between the parts and the clock need about three characters
        assert widths[0] > widths[1] + 3 * widths[2] * 0.9
    finally:
        page.firefox.set_window_size(1300, 900)


def test_a_post_is_suggested_edited_and_published(page, monkeypatch):
    twitter = use_fake_twitter(monkeypatch)
    page.open("posts")

    page.click("Suggest a post")
    text = page.field("Post")
    page.wait(lambda: text.get_property("value") == "A post about finance")
    text.send_keys(" and cats")
    page.open("posts")
    text = page.field("Post")
    assert text.get_property("value") == "A post about finance and cats"

    page.click("Post on X")
    page.wait_for("dialog", "Everybody on X can see it")
    page.click("Post on X", "dialog button")
    page.wait(lambda: twitter.posted == ["A post about finance and cats"])
    page.wait(lambda: text.get_property("value") == "")


def test_a_post_that_ends_while_another_page_is_open_is_not_offered_again(page, monkeypatch):
    use_fake_twitter(monkeypatch)
    go_on = threading.Event()
    published = []

    def publish_tweet(account_id, text):
        assert go_on.wait(5)
        published.append(text)

    monkeypatch.setattr(pipeline, "publish_tweet", publish_tweet)
    page.open("posts")
    page.field("Post").send_keys("Only once")
    page.click("Post on X")
    page.click("Post on X", "dialog button")
    page.wait(lambda: page.dashboard.jobs.running())

    page.firefox.get("about:blank")
    go_on.set()
    page.wait(lambda: published == ["Only once"] and not page.dashboard.jobs.running())
    page.open("posts")

    page.wait(lambda: page.field("Post").get_property("value") == "")


def test_accounts_schedules_and_settings_are_changed(page):
    page.open("accounts")
    page.click("Edit")
    persona = page.field("Voice and style")
    persona.send_keys("Dry humour")
    page.click("Save", "dialog button")
    page.wait_for(".persona", "Dry humour")
    assert cache.get_account("youtube", "yt-1")["persona"] == "Dry humour"

    page.open("schedules")
    page.click("Add a schedule")
    page.click("Add the schedule")
    page.wait_for(".rows li", "keeps it as a draft")
    page.firefox.find_element(By.CSS_SELECTOR, ".rows [role=switch]").click()
    page.wait_for(".rows li", "Paused")

    page.open("settings")
    assert not page.find("label", "Groq API key")
    page.field("Service").send_keys("Groq")
    page.field("Groq API key").send_keys("gsk-secret")
    page.click("Save changes")
    page.wait_for(".help", "A key is saved")
    assert "gsk-secret" not in page.firefox.page_source
    assert '"groq_api_key": "gsk-secret"' in (page.folder / "config.json").read_text()

    # Unsaved changes are not lost by accident
    page.field("Language of posts for X").send_keys("x")
    page.click("Home", ".nav a")
    page.click("Stay here")
    page.wait_for("h1", "Settings")


def test_a_password_is_asked_for_and_everything_works_with_the_keyboard(page):
    page.open()
    (page.folder / "config.json").write_text('{"dashboard_password": "correct horse battery"}')

    page.open()
    active = page.firefox.switch_to.active_element
    active.send_keys("wrong", Keys.ENTER)
    page.wait_for(".form-error", "not correct")
    active.send_keys("correct horse battery", Keys.ENTER)
    page.wait_for("h1", "Make your first Short")

    names = []
    for _ in range(8):
        page.firefox.switch_to.active_element.send_keys(Keys.TAB)
        names.append(page.firefox.execute_script("return document.activeElement.innerText.split('\\n')[0]"))
    assert "New Short" in names
    page.click("Log out")
    page.wait_for("label", "Password")


def test_the_page_continues_after_a_restart(page):
    page.open("schedules")
    # A new start has a new token
    page.dashboard.access.token = "another token"

    page.click("Add a schedule")
    page.click("Add the schedule")

    page.wait_for(".rows li", "Makes a Short")


@pytest.mark.parametrize("width", [390, 1600])
def test_nothing_is_wider_than_the_screen(page, width):
    make_draft(page.folder, title="W" * 100, topic="W" * 300, script="W" * 500)
    cache.update_account("youtube", "yt-1", lambda account: account.update(nickname="W" * 60, niche="W" * 400))
    page.firefox.set_window_size(width, 900)
    try:
        for path in ("home", "new", "posts", "accounts", "schedules", "settings", f"drafts/{drafts.list_drafts()[0]['id']}"):
            page.open(path)
            time.sleep(0.05)
            excess = page.firefox.execute_script(
                "return document.documentElement.scrollWidth - document.documentElement.clientWidth"
            )
            assert excess <= 0, path
    finally:
        page.firefox.set_window_size(1300, 900)


def test_signing_in_with_chatgpt(page, monkeypatch):
    monkeypatch.setattr(chatgpt, "AUTHORIZE_URL", f"{page.url}/icon.svg")

    def complete(login, values):
        with chatgpt._Store() as state:
            state["active"] = "oaiapp_1"
            state["accounts"]["oaiapp_1"] = {"email": HOSTILE, "access_token": "a", "scopes": [chatgpt.PLAN_SCOPE]}
        login.is_first = True
        config.save_config({"llm_provider": "chatgpt"})

    monkeypatch.setattr(chatgpt.Login, "_complete", complete)
    config.save_config({"llm_provider": "ollama"})
    page.open("settings")
    window = page.firefox.current_window_handle
    page.click("Continue with ChatGPT")
    page.wait(lambda: len(page.firefox.window_handles) == 2)
    page.firefox.switch_to.window([name for name in page.firefox.window_handles if name != window][0])
    page.wait(lambda: "redirect_uri" in page.firefox.current_url)
    query = parse_qs(urlsplit(page.firefox.current_url).query)
    page.firefox.close()
    page.firefox.switch_to.window(window)

    # The dashboard runs on another computer, so the address is pasted
    page.click("The last page does not load?", "summary")
    address = page.wait_for(".chatgpt form input")
    address.send_keys("nonsense", Keys.ENTER)
    page.wait_for(".chatgpt .form-error", "not the address")
    address.clear()
    address.send_keys(f"{query['redirect_uri'][0]}?code=1&state={query['state'][0]}", Keys.ENTER)

    page.wait_for("dialog h2", "You're using your ChatGPT plan")
    assert page.wait_for("dialog strong").text == HOSTILE
    page.click("Got it")
    page.wait(lambda: page.field("Service").get_attribute("value") == "chatgpt")
    page.open("new")
    page.wait_for(".composer-note", "Using ChatGPT plan")

    page.open("settings")
    page.click("Sign out")
    page.wait_for("button", "Use another account")
    assert not chatgpt.get_status()["is_signed_in"]
