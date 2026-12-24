import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
from unittest.mock import Mock
from unittest.mock import patch


ROOT_DIR = os.path.dirname(os.path.dirname(__file__))
SRC_DIR = os.path.join(ROOT_DIR, "src")

if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from classes.PostBridge import PostBridge
from classes.PostBridge import PostBridgeClientError
from post_bridge_integration import maybe_crosspost_youtube_short


class MockResponse:
    def __init__(self, status_code: int, json_data=None, text: str = "") -> None:
        self.status_code = status_code
        self._json_data = json_data
        self.text = text

    def json(self):
        if isinstance(self._json_data, Exception):
            raise self._json_data
        return self._json_data


class PostBridgeClientTests(unittest.TestCase):
    @patch("classes.PostBridge.time.sleep")
    def test_list_social_accounts_follows_pagination(self, _sleep_mock) -> None:
        session = Mock()
        session.request.side_effect = [
            MockResponse(
                200,
                {
                    "data": [{"id": 11, "platform": "tiktok", "username": "brand"}],
                    "meta": {
                        "next": "https://api.post-bridge.com/v1/social-accounts?offset=1&limit=1"
                    },
                },
            ),
            MockResponse(
                200,
                {
                    "data": [{"id": 12, "platform": "instagram", "username": "brand_ig"}],
                    "meta": {"next": None},
                },
            ),
        ]
        client = PostBridge("token", session=session)

        accounts = client.list_social_accounts(
            platforms=["tiktok", "instagram"],
            limit=1,
        )

        self.assertEqual(
            accounts,
            [
                {"id": 11, "platform": "tiktok", "username": "brand"},
                {"id": 12, "platform": "instagram", "username": "brand_ig"},
            ],
        )
        self.assertEqual(session.request.call_count, 2)

        first_call = session.request.call_args_list[0]
        self.assertEqual(first_call.args[0], "GET")
        self.assertEqual(
            first_call.args[1],
            "https://api.post-bridge.com/v1/social-accounts",
        )
        self.assertEqual(
            first_call.kwargs["params"],
            [("limit", 1), ("platform", "tiktok"), ("platform", "instagram")],
        )

        second_call = session.request.call_args_list[1]
        self.assertEqual(second_call.args[1], "https://api.post-bridge.com/v1/social-accounts?offset=1&limit=1")
        self.assertIsNone(second_call.kwargs["params"])

    @patch("classes.PostBridge.time.sleep")
    def test_create_post_retries_after_rate_limit(self, sleep_mock) -> None:
        session = Mock()
        session.request.side_effect = [
            MockResponse(429, {"message": "Too many requests"}),
            MockResponse(200, {"id": "post-123", "status": "processing"}),
        ]
        client = PostBridge("token", session=session)

        response = client.create_post(
            caption="Hello world",
            social_account_ids=[12, 34],
            media_ids=["media-1"],
        )

        self.assertEqual(response["id"], "post-123")
        self.assertEqual(session.request.call_count, 2)
        sleep_mock.assert_called_once()

    def test_upload_media_does_not_forward_api_bearer_token_to_signed_upload_url(self) -> None:
        session = Mock()
        session.request.side_effect = [
            MockResponse(
                200,
                {
                    "media_id": "media-123",
                    "upload_url": "https://signed-upload.example/path",
                },
            ),
            MockResponse(200, {}),
        ]
        client = PostBridge("token", session=session)

        with patch("classes.PostBridge.os.path.exists", return_value=True), patch(
            "classes.PostBridge.os.path.getsize", return_value=5
        ), patch("classes.PostBridge.mimetypes.guess_type", return_value=("video/mp4", None)), patch(
            "builtins.open",
            unittest.mock.mock_open(read_data=b"video"),
        ):
            media_id = client.upload_media("/tmp/video.mp4")

        self.assertEqual(media_id, "media-123")
        upload_call = session.request.call_args_list[1]
        self.assertEqual(upload_call.args[0], "PUT")
        self.assertEqual(upload_call.args[1], "https://signed-upload.example/path")
        self.assertEqual(upload_call.kwargs["headers"], {"Content-Type": "video/mp4"})

    @patch("classes.PostBridge.time.sleep")
    def test_request_rewinds_streamed_upload_body_before_retry(self, sleep_mock) -> None:
        session = Mock()
        session.request.side_effect = [
            MockResponse(500, {"message": "temporary error"}),
            MockResponse(200, {}),
        ]
        client = PostBridge("token", session=session)

        stream = unittest.mock.mock_open(read_data=b"video").return_value
        stream.seek = Mock()

        client._request(
            "PUT",
            "https://signed-upload.example/path",
            data=stream,
            headers={"Content-Type": "video/mp4"},
            expected_statuses={200},
            use_default_headers=False,
        )

        self.assertEqual(stream.seek.call_count, 2)
        stream.seek.assert_any_call(0)
        sleep_mock.assert_called_once()


class FakePostBridge(BaseHTTPRequestHandler):
    """Answers like the API documented at https://api.post-bridge.com/reference."""

    protocol_version = "HTTP/1.1"

    def _answer(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.server.requests.append((self.command, self.path, body))

        path = self.path.split("?")[0]
        status, answer = self.server.answers[path]
        if status is None:
            # The request was processed, but the connection broke before the answer
            self.close_connection = True
            return

        content = json.dumps(answer).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    do_GET = do_POST = do_PUT = _answer

    def log_message(self, *args) -> None:
        pass


class PostBridgeHttpTests(unittest.TestCase):
    def setUp(self) -> None:
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakePostBridge)
        self.server.requests = []
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.server.answers = {
            # Documented to answer with 201, unlike the other endpoints
            "/v1/media/create-upload-url": (
                201,
                {"media_id": "media-1", "upload_url": f"{self.base}/signed"},
            ),
            "/signed": (200, {}),
            "/v1/posts": (200, {"id": "post-1", "warnings": None}),
        }
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

        for patcher in (
            patch.object(PostBridge, "API_BASE", f"{self.base}/v1"),
            patch("classes.PostBridge.time.sleep"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

        media_file = tempfile.NamedTemporaryFile(suffix=".mp4")
        media_file.write(b"video")
        media_file.flush()
        self.addCleanup(media_file.close)
        self.media_path = media_file.name

    def test_upload_media_accepts_the_created_status(self) -> None:
        self.assertEqual(PostBridge("token").upload_media(self.media_path), "media-1")
        self.assertEqual(self.server.requests[-1], ("PUT", "/signed", b"video"))

    def test_crosspost_succeeds_without_warnings_in_the_answer(self) -> None:
        settings = {
            "enabled": True,
            "api_key": "token",
            "platforms": ["tiktok"],
            "account_ids": [12],
            "auto_crosspost": True,
        }
        with patch("post_bridge_integration.get_post_bridge_config", return_value=settings):
            result = maybe_crosspost_youtube_short(self.media_path, "My title", interactive=False)

        self.assertIs(result, True)
        self.assertEqual(json.loads(self.server.requests[-1][2])["media"], ["media-1"])

    def test_create_post_is_not_repeated_when_the_post_may_exist(self) -> None:
        for answer in ((500, {"message": "oops"}), (None, None)):
            with self.subTest(answer=answer):
                self.server.requests.clear()
                self.server.answers["/v1/posts"] = answer

                with self.assertRaises(PostBridgeClientError):
                    PostBridge("token").create_post("Hello", [12])

                self.assertEqual(len(self.server.requests), 1)

    def test_other_requests_are_repeated_after_a_server_error(self) -> None:
        self.server.answers["/v1/social-accounts"] = (503, {"message": "busy"})

        with self.assertRaises(PostBridgeClientError):
            PostBridge("token").list_social_accounts()

        self.assertEqual(len(self.server.requests), 3)


if __name__ == "__main__":
    unittest.main()
