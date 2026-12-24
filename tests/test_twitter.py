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
from classes.Twitter import UNUSABLE_PENALTY, Twitter, get_tweet_length, rate_post, shorten_tweet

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
        # A text for every request, or a list with one for each request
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
            self.server.prompts.append("\n".join(m["content"] for m in request["messages"]))
            reply = self.server.reply
            if isinstance(reply, list):
                reply = reply.pop(0)
            message = {"role": "assistant", "content": reply}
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


GOOD = "Darjeeling tastes of muscat grapes when it is picked in March, before the monsoon."
OTHER = "Cold brew needs eight hours in the fridge, and twice the leaves you would use for a pot."


def posts(*texts):
    return json.dumps({"posts": list(texts)})


def test_the_best_of_several_posts_is_taken(server):
    server.reply = [posts(
        "Tea is a real game-changer. Unlock the power of tea and dive into a new world today!",
        f"2. \u201c**{GOOD}**\u201d",
        f"{OTHER} #tea #coldbrew #drinks #summer",
    )]

    assert Twitter("acc", "nick", "", "tea").generate_post() == GOOD
    assert len(server.prompts) == 1
    assert "tea in English" in server.prompts[0]


def test_the_persona_and_earlier_posts_are_part_of_the_prompt(server, account):
    bot = Twitter("acc", "nick", "", "tea", persona="A grumpy tea merchant from Bern")
    bot.add_post({"content": f"{OTHER}\n#tea", "date": "x"})
    server.reply = [posts(GOOD)]

    bot.generate_post()

    assert "A grumpy tea merchant from Bern" in server.prompts[0]
    assert OTHER in server.prompts[0]


def test_similar_posts_are_not_repeated(server, account):
    bot = Twitter("acc", "nick", "", "tea")
    bot.add_post({"content": GOOD, "date": "x"})
    similar = GOOD.replace("tastes of", "tastes like").upper()
    server.reply = [posts(similar), posts(similar, OTHER)]

    assert bot.generate_post() == OTHER

    server.reply = [posts(GOOD)] * 3
    with pytest.raises(RuntimeError, match="only repeated a post"):
        bot.generate_post()


def test_a_model_that_cannot_write_json_is_asked_for_a_single_post(server):
    server.reply = f'"{GOOD}"'
    assert Twitter("acc", "nick", "", "tea").generate_post() == GOOD


def test_an_empty_reply_is_repeated(server):
    server.reply = [posts("", " "), posts(), posts(GOOD)]
    assert Twitter("acc", "nick", "", "tea").generate_post() == GOOD


def test_generate_post_uses_the_whole_limit(server):
    bot = Twitter("acc", "nick", "", "tea")
    server.reply = posts('**"' + "a" * 137 + " " + "b" * 137 + '"**')
    assert bot.generate_post() == "a" * 137 + " " + "b" * 137

    server.reply = posts("word " * 100)
    generated = bot.generate_post()
    assert generated.endswith("word...") and 270 < len(generated) <= 280


@pytest.mark.parametrize("reply", ["", '**""**'])
def test_empty_generated_post_raises(server, reply):
    server.reply = reply
    with pytest.raises(RuntimeError, match="returned no text"):
        Twitter("acc", "nick", "/never/opened", "tea").post()


def test_an_unreachable_model_is_reported(server, tmp_path):
    (tmp_path / "config.json").write_text('{"ollama_base_url": "http://127.0.0.1:9", "verbose": false}')
    with pytest.raises(llm_provider.LLMError, match="127.0.0.1:9"):
        Twitter("acc", "nick", "", "tea").generate_post()


@pytest.mark.parametrize("better, worse", [
    (GOOD, f"{GOOD} #a #b #c"),
    (GOOD, f"Did you know? {GOOD}"),
    (GOOD, "Tea."),
    (GOOD, GOOD + " \U0001f375\U0001f525\U0001f680\U0001f4af"),
    (f"{GOOD} #tea", f"{GOOD} #tea #drinks"),
])
def test_the_rules_for_posts(better, worse):
    assert rate_post(better, []) < rate_post(worse, [])


@pytest.mark.parametrize("text, is_similar", [
    (GOOD, True),
    (GOOD + " https://example.com", True),
    ("Before the monsoon, when it is picked in March, Darjeeling tastes of muscat grapes!", True),
    (OTHER, False),
    ("", True),
])
def test_what_counts_as_similar(text, is_similar):
    assert (rate_post(text, [GOOD]) >= UNUSABLE_PENALTY) is is_similar


def test_similar_posts_are_found_without_spaces():
    post = "\u671d\u306e\u7dd1\u8336\u306f\u4e00\u65e5\u306e\u59cb\u307e\u308a\u306b\u3074\u3063\u305f\u308a\u3067\u3059\u3002"
    other = "\u5915\u65b9\u306b\u98f2\u3080\u307b\u3046\u3058\u8336\u304c\u597d\u304d\u306a\u4eba\u3082\u591a\u3044\u3002"
    assert rate_post(post.replace("\u3002", "\u3088\u306d"), [post]) >= UNUSABLE_PENALTY
    assert rate_post(other, [post]) < UNUSABLE_PENALTY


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
