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
import classes.AFM as afm_module
import classes.Twitter as twitter_module
from browser import BrowserError, create_firefox, quit_browser
from classes.AFM import AffiliateMarketing

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
PAGES = {
    "/dp/1": "amazon_product.html",
    "/captcha": "amazon_captcha.html",
    "/compose/post": "x_compose.html",
}


class FakeHandler(BaseHTTPRequestHandler):
    """Serves Amazon and X fixtures and answers like Ollama."""

    def do_GET(self):
        page = PAGES.get(self.path)
        body = b"<title>Page Not Found</title><p>Sorry, no such page.</p>"
        if page:
            with open(os.path.join(FIXTURES, page), "rb") as file:
                body = file.read()
        self.respond(body)

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8")
        if self.path == "/sent":
            self.server.sent.append(body)
            self.respond(b"")
            return
        request = json.loads(body)
        self.server.prompts.append(request["messages"][0]["content"])
        message = {"role": "assistant", "content": "The best bottle. " * 40}
        self.respond(
            json.dumps({"model": "fake", "message": message, "done": True}).encode() + b"\n"
        )

    def respond(self, body):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def server(tmp_path, monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeHandler)
    server.daemon_threads = True
    server.url = f"http://127.0.0.1:{server.server_port}"
    server.sent = []
    server.prompts = []
    threading.Thread(target=server.serve_forever, daemon=True).start()

    (tmp_path / ".mp").mkdir()
    (tmp_path / "config.json").write_text(
        json.dumps({"headless": True, "verbose": False, "ollama_base_url": server.url})
    )
    monkeypatch.setattr(config, "ROOT_DIR", str(tmp_path))
    monkeypatch.setattr(cache, "ROOT_DIR", str(tmp_path))
    monkeypatch.setattr(llm_provider, "_selected_model", "fake")
    monkeypatch.setattr(twitter_module, "TWITTER_COMPOSE_URL", f"{server.url}/compose/post")
    monkeypatch.setattr(AffiliateMarketing, "PRODUCT_TIMEOUT", 1)
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def profile(tmp_path):
    path = tmp_path / "profile"
    path.mkdir()
    return str(path)


def test_scrapes_product_and_posts_pitch_with_one_profile(server, profile):
    cache.add_account("twitter", {"id": "acc", "posts": []})
    link = f"{server.url}/dp/1"

    afm = AffiliateMarketing(link, profile, "acc", "nick", "bottles")
    assert afm.product_title == "Steel Bottle, 1 Liter"
    assert afm.features == ["Keeps drinks cold for 24 hours", "Leakproof lid"]

    pitch = afm.generate_pitch()
    assert pitch.endswith(f"\nYou can buy the product here: {link}")
    assert "Leakproof lid" in server.prompts[0]
    assert "WebElement" not in server.prompts[0]

    # Twitter needs the same Firefox profile
    afm.share_pitch("twitter")
    assert len(server.sent) == 1
    assert server.sent[0].endswith(f"...\nYou can buy the product here: {link}")
    assert cache.get_account("twitter", "acc")["posts"][0]["content"] == server.sent[0]
    afm.quit()


@pytest.mark.parametrize(
    "path, message",
    [("/captcha", "captcha"), ("/gone", 'No product title found.*"Page Not Found"')],
)
def test_page_without_product_explains_why_and_closes_firefox(server, profile, path, message):
    # Issue #227: NoSuchElementException and a Firefox that kept running
    with pytest.raises(RuntimeError, match=message):
        AffiliateMarketing(server.url + path, profile, "acc", "nick", "bottles")

    firefox = create_firefox(profile)
    quit_browser(firefox)


def test_unreachable_page(server, profile):
    with pytest.raises(RuntimeError, match="Could not read the product page"):
        AffiliateMarketing("http://127.0.0.1:9/dp/1", profile, "acc", "nick", "bottles")


@pytest.mark.parametrize("link", ["", "amzn.to/abc", "ftp://amazon.com/x"])
def test_invalid_link_does_not_start_firefox(monkeypatch, link):
    monkeypatch.setattr(afm_module, "create_firefox", lambda _: pytest.fail("browser started"))
    with pytest.raises(ValueError, match="Affiliate link is invalid"):
        AffiliateMarketing(link, "/profile", "acc", "nick", "bottles")


def test_missing_profile(server):
    with pytest.raises(BrowserError, match="does not exist"):
        AffiliateMarketing(f"{server.url}/dp/1", "/does/not/exist", "acc", "nick", "bottles")


def test_unknown_platform(server, profile):
    afm = AffiliateMarketing(f"{server.url}/dp/1", profile, "acc", "nick", "bottles")
    with pytest.raises(ValueError, match="Unsupported platform"):
        afm.share_pitch("myspace")
