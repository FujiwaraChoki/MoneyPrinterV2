import json
import os
import sys
import threading
import pytest

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import cache
import config
import llm_provider
import classes.Twitter as twitter_module
from browser import BrowserError, create_firefox, quit_browser
from classes.Twitter import Twitter, get_tweet_length, shorten_tweet

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
LINK = "https://www.amazon.com/dp/B000000000?tag=someone-20&linkCode=" + "x" * 200


class FakeServer(ThreadingHTTPServer):
    """Serves the X fixture and answers like Ollama."""

    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), FakeHandler)
        self.url = f"http://127.0.0.1:{self.server_port}"
        self.sent = []
        self.prompts = []
        self.reply = ""


class FakeHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/logged-out"):
            self.send_response(302)
            self.send_header("Location", "/i/flow/login?redirect_after_login=%2Fcompose%2Fpost")
            self.end_headers()
            return

        body = b"<title>Log in to X</title>"
        if self.path.startswith("/compose"):
            with open(os.path.join(FIXTURES, "x_compose.html"), "rb") as file:
                body = file.read()
        self.respond(body, "text/html; charset=utf-8")

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8")
        if self.path == "/sent":
            self.server.sent.append(body)
            self.respond(b"", "text/plain")
        else:
            request = json.loads(body)
            self.server.prompts.append(request["messages"][0]["content"])
            message = {"role": "assistant", "content": self.server.reply}
            reply = {"model": request["model"], "message": message, "done": True}
            self.respond(json.dumps(reply).encode() + b"\n", "application/x-ndjson")

    def respond(self, body, content_type):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def server(tmp_path, monkeypatch):
    server = FakeServer()
    threading.Thread(target=server.serve_forever, daemon=True).start()

    (tmp_path / ".mp").mkdir()
    (tmp_path / "config.json").write_text(
        json.dumps(
            {
                "headless": True,
                "verbose": False,
                "twitter_language": "English",
                "ollama_base_url": server.url,
            }
        )
    )
    monkeypatch.setattr(config, "ROOT_DIR", str(tmp_path))
    monkeypatch.setattr(cache, "ROOT_DIR", str(tmp_path))
    monkeypatch.setattr(llm_provider, "_selected_model", "fake")
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def account(server):
    account = {"id": "acc", "nickname": "nick", "firefox_profile": "", "topic": "tea", "posts": []}
    cache.add_account("twitter", account)
    return account


@pytest.fixture(scope="module")
def shared_firefox(tmp_path_factory):
    root = tmp_path_factory.mktemp("shared")
    (root / "profile").mkdir()
    (root / "config.json").write_text('{"headless": true}')
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(config, "ROOT_DIR", str(root))
        firefox = create_firefox(str(root / "profile"))
    yield firefox
    quit_browser(firefox)


@pytest.fixture
def bot(server, account, shared_firefox, monkeypatch):
    """A bot that reuses one Firefox, open(mode) selects the behaviour of the page."""
    bot = Twitter("acc", "nick", "/unused/profile", "tea")
    bot.DIALOG_TIMEOUT = 1
    bot.TOAST_TIMEOUT = 1
    bot.ERROR_TOAST_TIMEOUT = 0.5
    bot.CONFIRM_TIMEOUT = 2
    bot.ELEMENT_TIMEOUT = 4
    monkeypatch.setattr(twitter_module, "create_firefox", lambda _: shared_firefox)
    monkeypatch.setattr(twitter_module, "quit_browser", lambda _: None)

    def select(mode):
        monkeypatch.setattr(
            twitter_module, "TWITTER_COMPOSE_URL", f"{server.url}/compose/post?mode={mode}"
        )
        return bot

    return select


def test_post_opens_and_closes_its_own_browser(server, account, tmp_path, monkeypatch):
    monkeypatch.setattr(twitter_module, "TWITTER_COMPOSE_URL", f"{server.url}/compose/post")
    profile = tmp_path / "profile"
    profile.mkdir()

    bot = Twitter("acc", "nick", str(profile), "tea")
    assert bot.browser is None, "the browser must only start when it is needed"
    bot.post("Hello from a test")

    assert server.sent == ["Hello from a test"]
    assert [post["content"] for post in bot.get_posts()] == ["Hello from a test"]
    assert bot.browser is None
    bot.quit()

    # Another process can use the profile right away
    firefox = create_firefox(str(profile))
    quit_browser(firefox)


def test_post_with_missing_profile(server, account):
    bot = Twitter("acc", "nick", "/does/not/exist", "tea")
    with pytest.raises(BrowserError, match="does not exist"):
        bot.post("Hello")
    assert bot.get_posts() == []


def test_types_emoji_and_line_breaks(server, bot):
    text = "Tea time \U0001f3b6\u2728 caf\u00e9 \u304a\u8336\n\nSecond line \U0001f469\u200d\U0001f4bb"
    bot("ok").post(text)
    assert [sent.split() for sent in server.sent] == [text.split()]


def test_pastes_if_typing_does_not_work(server, bot):
    bot("pasteonly").post("Pasted \U0001f3b6 text")
    assert server.sent == ["Pasted \U0001f3b6 text"]


def test_uses_the_inline_composer_without_dialog(server, bot):
    bot("inline").post("From the timeline")
    assert server.sent == ["From the timeline"]


def test_hashtag_suggestions_do_not_change_the_post(server, bot):
    bot("suggestions").post("About #tea\nand #coffee")
    assert [sent.split() for sent in server.sent] == [["About", "#tea", "and", "#coffee"]]


def test_closed_composer_counts_as_sent(server, bot):
    bot("quiet").post("No notification")
    assert server.sent == ["No notification"]
    assert len(bot("quiet").get_posts()) == 1


@pytest.mark.parametrize(
    "mode, message",
    [
        ("readonly", "Could not enter the text"),
        ("disabled", "stayed disabled"),
        ("ignore", "composer is still open"),
        ("duplicate", "You already said that"),
        ("rejected", "Something went wrong"),
    ],
)
def test_failed_posts_raise_and_are_not_saved(bot, mode, message):
    # Issue #226: these were all reported as "Posted to Twitter successfully!"
    failing = bot(mode)
    with pytest.raises(RuntimeError, match=message):
        failing.post("Will not work")
    assert failing.get_posts() == []


def test_logged_out_profile(server, bot, monkeypatch):
    logged_out = bot("ok")
    monkeypatch.setattr(twitter_module, "TWITTER_COMPOSE_URL", f"{server.url}/logged-out")
    with pytest.raises(RuntimeError, match="not logged into X"):
        logged_out.post("Hello")


def test_sent_post_without_account_in_cache_warns(server, bot, capsys):
    # Issue #226: the post silently disappeared from the history
    poster = bot("ok")
    cache.remove_account("twitter", "acc")
    with pytest.raises(KeyError):
        poster.add_post({"content": "x", "date": "y"})

    poster.post("Hello")
    assert server.sent == ["Hello"]
    assert "could not be saved" in capsys.readouterr().out


def test_long_pitch_keeps_its_link_when_posted(server, bot):
    pitch = "Great bottle. " * 40 + "\nYou can buy the product here: " + LINK
    bot("ok").post(pitch)
    assert server.sent[0].endswith(f"...\nYou can buy the product here: {LINK}")
    assert get_tweet_length(server.sent[0]) <= 280


def test_add_post_repairs_missing_post_list(server):
    cache.add_account("twitter", {"id": "old", "posts": None})
    bot = Twitter("old", "nick", "", "tea")
    assert bot.get_posts() == []
    bot.add_post({"content": "a", "date": "b"})
    bot.add_post({"content": "c", "date": "d"})
    assert [post["content"] for post in bot.get_posts()] == ["a", "c"]
    assert Twitter("unknown", "nick", "", "tea").get_posts() == []


def test_generate_post_uses_the_whole_limit(server):
    bot = Twitter("acc", "nick", "", "tea")
    server.reply = '**"' + "a" * 137 + " " + "b" * 137 + '"**'
    assert bot.generate_post() == "a" * 137 + " " + "b" * 137
    assert "tea in English" in server.prompts[0]

    server.reply = "word " * 100
    generated = bot.generate_post()
    assert generated.endswith("word...") and 270 < len(generated) <= 280


@pytest.mark.parametrize("reply", ["", '**""**'])
def test_empty_generated_post_raises(server, reply):
    server.reply = reply
    with pytest.raises(RuntimeError):
        Twitter("acc", "nick", "/never/opened", "tea").post()


def test_empty_text_raises():
    with pytest.raises(RuntimeError, match="no text"):
        Twitter("acc", "nick", "/never/opened", "tea").post("  \n")


@pytest.mark.parametrize(
    "text, length",
    [
        ("hello", 5),
        (LINK, 23),
        (f"a {LINK}.", 26),
        ("see example.com", 27),
        ("\u304a\u8336", 4),
        ("\U0001f3b6", 2),
        ("caf\u00e9 \u201cok\u201d \u2013", 11),
        ("costs 3.50 e.g. here", 20),
    ],
)
def test_tweet_length(text, length):
    assert get_tweet_length(text) == length


@pytest.mark.parametrize(
    "text",
    [
        "word " * 200,
        "x" * 1000,
        "\u304a\u8336" * 300,
        "\U0001f469\u200d\U0001f4bb" * 200,
        "Look " * 60 + LINK,
        "Look " * 53 + LINK + " and more text after it",
        "Look " * 60 + "\n" + "Buy " * 60 + LINK,
        "\n".join([LINK] * 30),
    ],
)
def test_shorten_tweet(text):
    short = shorten_tweet(text)
    assert 230 < get_tweet_length(short) <= 280
    if text.endswith(LINK):
        assert short.endswith(LINK)
    # Links are either complete or gone
    assert short.count("https") == short.count(LINK)


def test_short_texts_stay_unchanged():
    assert shorten_tweet(f"  Look at this: {LINK}\n") == f"Look at this: {LINK}"
