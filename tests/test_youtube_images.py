"""The image API client, against a local HTTP server."""

import base64
import json
import os
import sys
import threading

from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO

import pytest

from PIL import Image

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")

if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import config
from classes import YouTube as module
from classes.YouTube import ImageGenerationError, VideoGenerationError, YouTube


def _image_body(mode="RGB", image_format="JPEG"):
    buffer = BytesIO()
    Image.new(mode, (9, 16)).save(buffer, image_format)
    data = base64.b64encode(buffer.getvalue()).decode()
    part = {"inlineData": {"mimeType": f"image/{image_format.lower()}", "data": data}}
    return {"candidates": [{"content": {"parts": [{"text": "Here it is"}, part]}}]}


IMAGE = (200, {}, _image_body())
BLOCKED = (200, {}, {"candidates": [{"content": None, "finishReason": "SAFETY"}]})


def _error(status, message="Resource has been exhausted", headers=None, details=()):
    body = {"error": {"code": status, "message": message, "details": list(details)}}
    return status, headers or {}, body


class ImageApi(BaseHTTPRequestHandler):
    def do_POST(self):
        server = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        server.requests.append((self.path, self.headers["x-goog-api-key"], body))
        reply = server.replies[min(len(server.requests), len(server.replies)) - 1]
        if reply is None:
            # Connection dropped without an answer
            self.connection.close()
            return
        status, headers, content = reply
        content = content if isinstance(content, bytes) else json.dumps(content).encode()
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, *args):
        pass


@pytest.fixture
def api(tmp_path, monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), ImageApi)
    server.requests, server.replies = [], [IMAGE]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    for target in (config, module):
        monkeypatch.setattr(target, "ROOT_DIR", str(tmp_path))
    (tmp_path / "config.json").write_text(
        json.dumps(
            {
                "nanobanana2_api_key": "secret",
                "nanobanana2_api_base_url": f"http://127.0.0.1:{server.server_port}/v1/",
                "nanobanana2_model": "banana",
            }
        )
    )
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def sleeps(monkeypatch):
    """Records the delays instead of waiting."""
    delays = []
    monkeypatch.setattr(module.time, "sleep", delays.append)
    return delays


@pytest.fixture
def youtube(api, sleeps):
    youtube = YouTube("yt-1", "nick", "/no/profile", "space", "English")
    youtube.image_prompts = ["one", "two", "three", "four"]
    return youtube


def test_image_is_requested_and_stored(youtube, api, sleeps):
    path = youtube.generate_image("A cat")

    (url, key, body), = api.requests
    assert url == "/v1/models/banana:generateContent"
    assert key == "secret"
    assert body["contents"][0]["parts"][0]["text"] == "A cat"
    assert body["generationConfig"]["imageConfig"]["aspectRatio"] == "9:16"
    with Image.open(path) as image:
        assert (image.format, image.size) == ("PNG", (9, 16))
    assert youtube.images == [path]
    assert sleeps == []


def test_rate_limit_is_retried_with_growing_delay(youtube, api, sleeps):
    # Issue 266: every 429 lost an image
    api.replies = [_error(429), _error(503), None, IMAGE]
    youtube.generate_image("A cat")
    assert sleeps == [4, 8, 16]
    assert len(youtube.images) == 1


@pytest.mark.parametrize(
    "reply",
    [
        _error(429, headers={"Retry-After": "21"}),
        _error(429, details=[{"@type": "google.rpc.RetryInfo", "retryDelay": "21.0s"}]),
    ],
    ids=["header", "body"],
)
def test_requested_delay_is_respected(youtube, api, sleeps, reply):
    api.replies = [reply, IMAGE]
    youtube.generate_image("A cat")
    assert sleeps == [21]


def test_too_long_requested_delay_is_an_error(youtube, api, sleeps):
    retry_at = datetime.now(timezone.utc) + timedelta(hours=2)
    api.replies = [_error(429, headers={"Retry-After": format_datetime(retry_at, usegmt=True)})]

    # Nobody waits two hours for an image
    with pytest.raises(ImageGenerationError, match=r"try again in 7[12]\d\d seconds"):
        youtube.generate_image("A cat")
    assert sleeps == []


def test_exhausted_quota_stops_all_requests(youtube, api, sleeps):
    api.replies = [IMAGE, _error(429)]

    assert len(youtube.generate_images()) == 1

    # One image, then a single image worth of attempts instead of three
    assert len(api.requests) == 1 + module.IMAGE_MAX_ATTEMPTS
    assert sum(sleeps) == 60


def test_no_images_is_a_clear_error(youtube, api):
    api.replies = [_error(429, "You exceeded your current quota")]
    with pytest.raises(VideoGenerationError, match="No images.*429 You exceeded your current"):
        youtube.generate_images()


def test_single_failures_do_not_stop_the_video(youtube, api):
    unusable = {"mimeType": "image/png", "data": base64.b64encode(b"not an image").decode()}
    broken = {"candidates": [{"content": {"parts": [{"inlineData": unusable}]}}]}
    api.replies = [BLOCKED, (200, {}, broken), IMAGE, (200, {}, b"<html>")]
    assert len(youtube.generate_images()) == 1
    assert len(api.requests) == 4


def test_gives_up_after_several_failures_in_a_row(youtube, api):
    api.replies = [BLOCKED]
    with pytest.raises(VideoGenerationError, match="returned no image"):
        youtube.generate_images()
    assert len(api.requests) == module.IMAGE_MAX_FAILURES_IN_A_ROW


@pytest.mark.parametrize("status", [401, 403, 404])
def test_wrong_key_or_model_is_not_retried(youtube, api, sleeps, status):
    api.replies = [_error(status, "API key not valid")]
    with pytest.raises(VideoGenerationError, match=f"HTTP {status} API key not valid"):
        youtube.generate_images()
    assert len(api.requests) == 1
    assert sleeps == []


def test_other_image_modes(youtube, api):
    api.replies = [(200, {}, _image_body("CMYK")), (200, {}, _image_body("RGBA", "PNG"))]
    youtube.generate_image("A cat")
    youtube.generate_image("A cat")
    assert len(youtube.images) == 2
