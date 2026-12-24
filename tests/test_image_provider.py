"""The image providers, against a local HTTP server."""

import base64
import http.server
import json
import os
import sys
import threading

from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from io import BytesIO
from urllib.parse import parse_qs, urlsplit

import pytest

from PIL import Image

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")

if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import api_client
import config
import image_provider
from image_provider import ImageError


def _image(mode="RGB", image_format="JPEG", size=(9, 16)):
    buffer = BytesIO()
    Image.new(mode, size).save(buffer, image_format)
    return buffer.getvalue()


def _gemini(image=None, mime_type="image/jpeg"):
    data = base64.b64encode(image or _image()).decode()
    part = {"inlineData": {"mimeType": mime_type, "data": data}}
    return 200, {"candidates": [{"content": {"parts": [{"text": "Here it is"}, part]}}]}


BLOCKED = (200, {"candidates": [{"content": None, "finishReason": "IMAGE_SAFETY"}]})


def _error(status, message="Resource has been exhausted", headers=None, **error):
    body = {"error": {"code": status, "message": message, **error}}
    return status, body, headers or {}


class ImageApi(http.server.BaseHTTPRequestHandler):
    def answer(self, body=None):
        server = self.server
        if self.path.startswith("/files/"):
            server.downloads.append((self.path, dict(self.headers)))
            is_found = "missing" not in self.path
            reply = (200, _image()) if is_found else (404, b"gone")
        else:
            server.requests.append((self.path, dict(self.headers), body))
            reply = server.replies[min(len(server.requests), len(server.replies)) - 1]
        if reply is None:
            # Connection dropped without an answer
            self.connection.close()
            return
        status, content, headers = (*reply, {})[:3]
        data = content if isinstance(content, bytes) else json.dumps(content).encode()
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.answer()

    def do_POST(self):
        self.answer(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))

    def log_message(self, *args):
        pass


@pytest.fixture
def sleeps(monkeypatch):
    """Records the delays instead of waiting."""
    delays = []
    monkeypatch.setattr(api_client.time, "sleep", delays.append)
    return delays


@pytest.fixture
def api(tmp_path, monkeypatch, sleeps):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), ImageApi)
    server.requests, server.downloads, server.replies = [], [], [_gemini()]
    server.url = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()

    monkeypatch.setattr(config, "ROOT_DIR", str(tmp_path))
    monkeypatch.setattr(image_provider, "PEXELS_BASE_URL", f"{server.url}/v1")
    monkeypatch.setattr(image_provider, "_recent_photos", image_provider.deque(maxlen=100))
    for name in ("GEMINI_API_KEY", "OPENAI_API_KEY", "PEXELS_API_KEY"):
        monkeypatch.delenv(name, raising=False)

    def configure(**values):
        (tmp_path / "config.json").write_text(json.dumps(values))

    server.configure = configure
    configure(
        nanobanana2_api_key="secret-key",
        nanobanana2_api_base_url=f"{server.url}/v1/",
        nanobanana2_model="banana",
    )
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def path(tmp_path):
    return str(tmp_path / "new" / "image.png")


# Gemini


def test_gemini_image_is_requested_and_stored(api, sleeps, path):
    assert image_provider.generate_image("A cat", path) == path

    ((url, headers, body),) = api.requests
    assert url == "/v1/models/banana:generateContent"
    assert headers["x-goog-api-key"] == "secret-key"
    assert "Authorization" not in headers
    assert body["contents"][0]["parts"][0]["text"] == "A cat"
    assert body["generationConfig"]["imageConfig"]["aspectRatio"] == "9:16"
    with Image.open(path) as image:
        assert (image.format, image.mode, image.size) == ("PNG", "RGB", (9, 16))
    assert image_provider.get_image_credit(path) is None
    assert sleeps == []


def test_shut_down_gemini_preview_is_replaced(api, path):
    api.configure(
        nanobanana2_api_key="k",
        nanobanana2_api_base_url=api.url,
        nanobanana2_model="gemini-3.1-flash-image-preview",
    )
    image_provider.generate_image("A cat", path)
    assert api.requests[0][0] == "/models/gemini-3.1-flash-image:generateContent"


def test_rate_limit_is_retried_with_growing_delay(api, sleeps, path):
    # Issue 266: every 429 lost an image
    api.replies = [_error(429), _error(503), None, _gemini()]
    image_provider.generate_image("A cat", path)
    assert sleeps == [4, 8, 16]


@pytest.mark.parametrize(
    "reply",
    [
        _error(429, headers={"Retry-After": "21"}),
        _error(429, details=[{"@type": "google.rpc.RetryInfo", "retryDelay": "21.0s"}]),
    ],
    ids=["header", "body"],
)
def test_requested_delay_is_respected(api, sleeps, path, reply):
    api.replies = [reply, _gemini()]
    image_provider.generate_image("A cat", path)
    assert sleeps == [21]


def test_too_long_requested_delay_is_an_error(api, sleeps, path):
    # Nobody waits two hours for an image
    retry_at = datetime.now(timezone.utc) + timedelta(hours=2)
    api.replies = [_error(429, headers={"Retry-After": format_datetime(retry_at, usegmt=True)})]
    with pytest.raises(ImageError, match=r"try again in 7[12]\d\d seconds") as error:
        image_provider.generate_image("A cat", path)
    assert error.value.is_permanent
    assert sleeps == []


def test_exhausted_quota_is_permanent(api, sleeps, path):
    api.replies = [_error(429)]
    with pytest.raises(ImageError, match="exhausted.*after 5 attempts") as error:
        image_provider.generate_image("A cat", path)
    assert error.value.is_permanent
    assert sum(sleeps) == 60


@pytest.mark.parametrize(
    "reply",
    [
        _error(401, "Wrong key secret-key"),
        _error(403, "No access"),
        _error(404, "No such model"),
        # This is how Gemini really answers to a wrong key
        _error(400, "API key not valid", details=[{"reason": "API_KEY_INVALID"}]),
    ],
)
def test_wrong_key_or_model_is_permanent(api, sleeps, path, reply):
    api.replies = [reply]
    with pytest.raises(ImageError, match=f"HTTP {reply[0]}") as error:
        image_provider.generate_image("A cat", path)
    assert error.value.is_permanent
    assert "secret-key" not in str(error.value)
    assert len(api.requests) == 1
    assert sleeps == []


@pytest.mark.parametrize(
    "reply, message",
    [
        (BLOCKED, "no image for this prompt.*IMAGE_SAFETY"),
        ((200, {"promptFeedback": {"blockReason": "PROHIBITED"}}), "PROHIBITED"),
        (_gemini(b"not an image"), "unusable image"),
        ((200, b"<html>"), "invalid response"),
        (_error(400, "Prompt is too long"), "Prompt is too long"),
    ],
)
def test_other_prompts_can_work_after_an_unusable_response(api, path, reply, message):
    api.replies = [reply]
    with pytest.raises(ImageError, match=message) as error:
        image_provider.generate_image("A cat", path)
    assert not error.value.is_permanent
    assert not os.path.exists(path)


@pytest.mark.parametrize("mode, image_format", [("CMYK", "JPEG"), ("RGBA", "PNG"), ("P", "GIF")])
def test_other_image_modes(api, path, mode, image_format):
    api.replies = [_gemini(_image(mode, image_format))]
    image_provider.generate_image("A cat", path)
    with Image.open(path) as image:
        assert image.mode == "RGB"


def test_unwritable_file_is_reported(api, tmp_path):
    with pytest.raises(ImageError, match="Could not write"):
        image_provider.generate_image("A cat", str(tmp_path))


# OpenAI-compatible


def test_openai_image(api, path):
    api.replies = [(200, {"data": [{"b64_json": base64.b64encode(_image()).decode()}]})]
    # Without a key, a local server has to work as well
    api.configure(
        image_provider="openai",
        openai_api_key="only-for-openai",
        openai_image_base_url=f"{api.url}/v1/",
        openai_image_model="sd-turbo",
        openai_image_size="512x896",
    )
    image_provider.generate_image("A cat", path)

    ((url, headers, body),) = api.requests
    assert url == "/v1/images/generations"
    assert "Authorization" not in headers
    assert body == {"model": "sd-turbo", "prompt": "A cat", "size": "512x896", "n": 1}
    with Image.open(path) as image:
        assert image.size == (9, 16)


def test_openai_image_link_is_downloaded_without_the_key(api, path):
    api.configure(
        image_provider="openai", openai_image_base_url=api.url, openai_image_api_key="secret-key"
    )
    api.replies = [(200, {"data": [{"url": "/files/1.png"}]})]
    image_provider.generate_image("A cat", path)
    assert os.path.exists(path)
    assert api.requests[0][1]["Authorization"] == "Bearer secret-key"
    assert "Authorization" not in api.downloads[0][1]

    api.replies = [(200, {"data": [{"url": f"{api.url}/files/missing.png"}]})]
    with pytest.raises(ImageError, match="Could not download.*404") as error:
        image_provider.generate_image("A cat", path)
    assert not error.value.is_permanent


def test_openai_without_image(api, path):
    api.configure(image_provider="openai", openai_image_base_url=api.url)
    api.replies = [(200, {"data": []})]
    with pytest.raises(ImageError, match="no image"):
        image_provider.generate_image("A cat", path)


# Pexels


def _photos(api, *ids, name="photo"):
    return 200, {
        "photos": [
            {
                "id": number,
                "url": f"https://www.pexels.com/photo/{number}/",
                "photographer": "Jané Doe",
                "src": {"original": f"{api.url}/files/{name}-{number}.jpeg"},
            }
            for number in ids
        ]
    }


@pytest.fixture
def pexels(api):
    api.configure(image_provider="pexels", pexels_api_key="secret-key")
    return api


def test_pexels_photo(pexels, path):
    pexels.replies = [_photos(pexels, 1, 2)]
    prompt = "A dramatic cinematic close-up of a black hole swallowing a bright star, 8k, ultra detailed"
    image_provider.generate_image(prompt, path)

    ((url, headers, _),) = pexels.requests
    assert urlsplit(url).path == "/v1/search"
    query = parse_qs(urlsplit(url).query)
    assert query["query"] == ["black hole swallowing star"]
    assert query["orientation"] == ["portrait"]
    assert headers["Authorization"] == "secret-key"

    ((url, headers),) = pexels.downloads
    assert url == f"/files/photo-1.jpeg?{image_provider.PEXELS_CROP}"
    assert "Authorization" not in headers
    assert os.path.exists(path)
    credit = "Photo by Jané Doe on Pexels: https://www.pexels.com/photo/1/"
    assert image_provider.get_image_credit(path) == credit


def test_pexels_photos_are_not_repeated(pexels, path):
    pexels.replies = [_photos(pexels, 1, 2)]
    for _ in range(3):
        image_provider.generate_image("Star", path)
    files = [urlsplit(url).path for url, _ in pexels.downloads]
    # There are only two, the first one is better than nothing
    assert files == ["/files/photo-1.jpeg", "/files/photo-2.jpeg", "/files/photo-1.jpeg"]


def test_pexels_search_gets_broader(pexels, path):
    pexels.replies = [_photos(pexels), _photos(pexels), _photos(pexels, 7)]
    image_provider.generate_image("Astronaut riding purple unicorn", path)
    queries = [parse_qs(urlsplit(url).query)["query"][0] for url, _, _ in pexels.requests]
    assert queries == ["astronaut riding purple unicorn", "astronaut riding", "astronaut"]


@pytest.mark.parametrize("prompt", ["Xyzzy", "A photo of the 8k"])
def test_pexels_without_a_match(pexels, path, prompt):
    pexels.replies = [_photos(pexels)]
    with pytest.raises(ImageError, match="Pexels has no photo") as error:
        image_provider.generate_image(prompt, path)
    assert not error.value.is_permanent


def test_pexels_error_message(pexels, path):
    pexels.replies = [(401, {"status": 401, "code": "Unauthorized", "message": "Invalid API key"})]
    with pytest.raises(ImageError, match="^Pexels: HTTP 401 Invalid API key$"):
        image_provider.generate_image("Star", path)


# Settings


@pytest.mark.parametrize(
    "settings, message",
    [
        ({}, "nanobanana2_api_key.*GEMINI_API_KEY"),
        ({"image_provider": "openai"}, "openai_image_api_key.*OPENAI_API_KEY"),
        ({"image_provider": "pexels"}, "pexels_api_key.*PEXELS_API_KEY"),
    ],
)
def test_missing_key(api, monkeypatch, path, settings, message):
    api.configure(**settings)
    with pytest.raises(ImageError, match=message) as error:
        image_provider.generate_image("A cat", path)
    assert error.value.is_permanent
    assert str(error.value) == image_provider.check_image_provider()

    monkeypatch.setenv(message.split("*")[1], "k")
    assert image_provider.check_image_provider() is None


def test_unknown_provider(api, path):
    api.configure(image_provider="midjourney")
    with pytest.raises(config.ConfigError, match="midjourney.*pexels"):
        image_provider.generate_image("A cat", path)
