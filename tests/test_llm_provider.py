import http.server
import json
import os
import sys
import threading
import unittest
from unittest.mock import patch


ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")

if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import llm_provider
from llm_provider import LLMError


class FakeOllama(http.server.BaseHTTPRequestHandler):
    """Speaks the parts of the Ollama HTTP API that MPV2 uses."""

    reply = ""
    raw_response: tuple[int, bytes] | None = None
    chats: list[dict] = []

    def respond(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        models = [{"model": "zeta:1b"}, {"model": "alpha:1b"}]
        self.respond(200, json.dumps({"models": models}).encode())

    def do_POST(self) -> None:
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.chats.append(request)
        if self.raw_response:
            self.respond(*self.raw_response)
        elif request["model"] == "missing":
            self.respond(404, b'{"error": "model \'missing\' not found"}')
        else:
            message = {"role": "assistant", "content": self.reply}
            self.respond(200, json.dumps({"message": message, "done": True}).encode())

    def log_message(self, *args) -> None:
        pass


class LLMProviderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self) -> None:
        FakeOllama.reply = "Hello"
        FakeOllama.raw_response = None
        FakeOllama.chats = []
        self.url = f"http://127.0.0.1:{self.server.server_port}"

        for name, value in {
            "get_ollama_base_url": lambda: self.url,
            "_selected_model": None,
        }.items():
            patcher = patch.object(llm_provider, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def assert_error(self, *expected: str, model: str = "test") -> None:
        with self.assertRaises(LLMError) as context:
            llm_provider.generate_text("Hi", model_name=model)
        self.assertIsInstance(context.exception, RuntimeError)
        for text in expected:
            self.assertIn(text, str(context.exception))

    def test_generate_text(self) -> None:
        FakeOllama.reply = "  Hello\n"
        llm_provider.select_model("selected")

        self.assertEqual(llm_provider.get_active_model(), "selected")
        self.assertEqual(llm_provider.generate_text("Hi"), "Hello")
        self.assertEqual(llm_provider.generate_text("Hi", model_name="other"), "Hello")

        self.assertEqual([chat["model"] for chat in FakeOllama.chats], ["selected", "other"])
        self.assertEqual(FakeOllama.chats[0]["messages"], [{"role": "user", "content": "Hi"}])

    def test_list_models(self) -> None:
        self.assertEqual(llm_provider.list_models(), ["alpha:1b", "zeta:1b"])

    def test_no_model_selected(self) -> None:
        with self.assertRaises(LLMError):
            llm_provider.generate_text("Hi")

    def test_server_not_running(self) -> None:
        self.url = "http://127.0.0.1:9"

        self.assert_error("Could not connect", self.url, "ollama serve")
        with self.assertRaisesRegex(LLMError, "Could not connect"):
            llm_provider.list_models()

    def test_model_not_installed(self) -> None:
        self.assert_error("not installed", "ollama pull missing", model="missing")

    def test_other_failures(self) -> None:
        responses = {
            "server error": (500, b'{"error": "out of memory"}'),
            "wrong path": (404, b"404 page not found"),
            "not ollama": (200, b"<html></html>"),
            "unexpected json": (200, b"{}"),
        }
        for name, response in responses.items():
            with self.subTest(name):
                FakeOllama.raw_response = response
                self.assert_error(self.url)

        self.url = "http://localhost:port"
        self.assert_error("ollama_base_url")

    def test_empty_replies(self) -> None:
        for reply in ("", " \n", None, "<think>hm</think>\n", "<think>never finished"):
            with self.subTest(reply):
                FakeOllama.reply = reply
                self.assert_error("empty reply")
                with self.assertRaises(llm_provider.EmptyReplyError):
                    llm_provider.generate_text("Hi", "test")

    def test_thinking_is_removed(self) -> None:
        replies = {
            "<think>\nHm.\nOk.\n</think>\n\nAnswer": "Answer",
            "<THINK>a</THINK>One <think>b</think>two": "One two",
            "Opened in the prompt.</think>Answer": "Answer",
            "Answer <think>cut off": "Answer",
            "a < b, I think > b": "a < b, I think > b",
        }
        for reply, expected in replies.items():
            with self.subTest(reply):
                FakeOllama.reply = reply
                self.assertEqual(llm_provider.generate_text("Hi", "test"), expected)


if __name__ == "__main__":
    unittest.main()
