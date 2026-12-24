import http.server
import json
import os
import sys
import threading
import unittest
from unittest.mock import patch

import pytest


ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")

if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import api_client
import config
import llm_provider
from llm_provider import LLMError


class FakeOllama(http.server.BaseHTTPRequestHandler):
    """Speaks the parts of the Ollama HTTP API that MPV2 uses."""

    reply = ""
    raw_response: tuple[int, bytes] | None = None
    chats: list[dict] = []
    # The context Ollama chooses, and the one the model needs to finish its reply
    context = needed_context = 4096

    def respond(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        models = [{"model": "zeta:1b"}, {"model": "alpha:1b"}]
        if self.path == "/api/ps":
            models = [{"model": "test:latest", "context_length": self.context}]
        self.respond(200, json.dumps({"models": models}).encode())

    def do_POST(self) -> None:
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.chats.append(request)
        if self.raw_response:
            self.respond(*self.raw_response)
        elif request["model"] == "missing":
            self.respond(404, b'{"error": "model \'missing\' not found"}')
        else:
            context = (request.get("options") or {}).get("num_ctx", self.context)
            is_cut = context < self.needed_context
            message = {"role": "assistant", "content": "" if is_cut else self.reply}
            body = {"message": message, "done": True, "done_reason": "length" if is_cut else "stop"}
            self.respond(200, json.dumps(body).encode())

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
        FakeOllama.context = FakeOllama.needed_context = 4096
        self.url = f"http://127.0.0.1:{self.server.server_port}"

        for name, value in {
            "get_ollama_base_url": lambda: self.url,
            "get_llm_provider": lambda: "ollama",
            "get_llm_model": lambda: "",
            "_selected_model": None,
            "_selected_provider": None,
            "_with_large_context": set(),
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
        # Several are installed, so the user has to choose
        with self.assertRaisesRegex(LLMError, "Set ollama_model in config.json or choose one"):
            llm_provider.generate_text("Hi")

    def test_the_only_model_is_used(self) -> None:
        with patch.object(llm_provider, "_list_ollama_models", lambda: ["only:1b"]):
            self.assertEqual(llm_provider.find_model(), "only:1b")
            llm_provider.generate_text("Hi")
        self.assertEqual(FakeOllama.chats[0]["model"], "only:1b")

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

    def test_system_prompt_and_schema(self) -> None:
        FakeOllama.reply = '{"title": "Hi"}'
        schema = {
            "type": "object",
            "properties": {"title": {"type": "string"}},
            "required": ["title"],
        }
        llm_provider.select_model("selected")

        self.assertEqual(llm_provider.generate_json("Hi", schema, "Be nice"), {"title": "Hi"})

        (chat,) = FakeOllama.chats
        self.assertEqual(chat["format"], schema)
        self.assertEqual(chat["messages"][0], {"role": "system", "content": "Be nice"})
        self.assertIn('"required": ["title"]', chat["messages"][1]["content"])

    def test_empty_replies(self) -> None:
        for reply in ("", " \n", None, "<think>hm</think>\n", "<think>never finished"):
            with self.subTest(reply):
                FakeOllama.reply = reply
                self.assert_error("empty reply")
                with self.assertRaises(llm_provider.EmptyReplyError):
                    llm_provider.generate_text("Hi", "test")

    def test_a_reply_that_does_not_fit_gets_more_context(self) -> None:
        FakeOllama.needed_context = 10000
        self.assertEqual(llm_provider.generate_text("Hi", "test"), "Hello")
        self.assertEqual(llm_provider.generate_text("Hi", "test"), "Hello")
        # Only the first request finds out
        contexts = [chat.get("options", {}).get("num_ctx") for chat in FakeOllama.chats]
        self.assertEqual(contexts, [None, 16384, 16384])

    def test_a_large_context_is_not_made_smaller(self) -> None:
        FakeOllama.context, FakeOllama.needed_context = 32768, 100000
        self.assert_error("empty reply")
        self.assertEqual(len(FakeOllama.chats), 1)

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



# OpenAI-compatible providers


def _reply(content, **choice):
    message = {"role": "assistant", "content": content}
    return 200, {"choices": [{"message": message, "finish_reason": "stop", **choice}]}


def _error(status, message, code=None, headers=None):
    return status, {"error": {"message": message, "code": code}}, headers or {}


class FakeOpenAI(http.server.BaseHTTPRequestHandler):
    """Speaks the parts of the OpenAI API that MPV2 uses."""

    def answer(self, body=None):
        server = self.server
        server.requests.append((self.path, self.headers.get("Authorization"), body))
        reply = server.replies[min(len(server.requests), len(server.replies)) - 1]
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
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeOpenAI)
    server.requests, server.replies = [], [_reply("Hello")]
    server.url = f"http://127.0.0.1:{server.server_port}/v1"
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()

    monkeypatch.setattr(config, "ROOT_DIR", str(tmp_path))
    for name in ("OPENAI_BASE_URL", "OPENROUTER_BASE_URL", "GROQ_BASE_URL"):
        monkeypatch.setattr(llm_provider, name, server.url)
    for name in ("OPENAI_API_KEY", "OPENROUTER_API_KEY", "GROQ_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(llm_provider, "_selected_model", None)
    monkeypatch.setattr(llm_provider, "_selected_provider", None)
    monkeypatch.setattr(llm_provider, "_without_schema_support", set())

    def configure(**values):
        (tmp_path / "config.json").write_text(json.dumps(values))

    server.configure = configure
    configure(
        llm_provider="custom",
        custom_llm_base_url=f"{server.url}/",
        custom_llm_api_key="secret-key",
        custom_llm_model="llama",
    )
    yield server
    server.shutdown()
    server.server_close()


SCHEMA = {
    "type": "object",
    "properties": {"title": {"type": "string"}},
    "required": ["title"],
    "additionalProperties": False,
}


@pytest.mark.parametrize("provider", ["openai", "openrouter", "groq"])
def test_api_key_and_model_of_each_provider(api, monkeypatch, provider):
    api.configure(llm_provider=provider, **{f"{provider}_api_key": " from-file\n"})
    assert llm_provider.generate_text("Hi", system="Be nice") == "Hello"

    # The environment is used without a key in the file
    api.configure(llm_provider=provider, **{f"{provider}_model": "other"})
    assert f"{provider}_api_key" in llm_provider.check_llm_provider()
    with pytest.raises(LLMError, match=f"{provider.upper()}_API_KEY"):
        llm_provider.generate_text("Hi")
    monkeypatch.setenv(f"{provider.upper()}_API_KEY", "from-env")
    assert llm_provider.check_llm_provider() is None
    llm_provider.generate_text("Hi")

    first, second = api.requests
    assert first[:2] == ("/v1/chat/completions", "Bearer from-file")
    assert first[2] == {
        "model": config.DEFAULTS[f"{provider}_model"],
        "messages": [
            {"role": "system", "content": "Be nice"},
            {"role": "user", "content": "Hi"},
        ],
    }
    assert second[1] == "Bearer from-env"
    assert second[2]["model"] == "other"


def test_custom_server_without_key(api):
    api.configure(llm_provider="custom")
    assert "custom_llm_base_url" in llm_provider.check_llm_provider()

    api.configure(llm_provider="custom", custom_llm_base_url=api.url)
    assert "custom_llm_model" in llm_provider.check_llm_provider()
    with pytest.raises(LLMError, match="custom_llm_model"):
        llm_provider.generate_text("Hi")

    assert llm_provider.generate_text("Hi", "llama") == "Hello"
    assert api.requests[0][1] is None


def test_selected_model_belongs_to_its_provider(api):
    llm_provider.select_model("mine")
    assert llm_provider.get_active_model() == "mine"
    api.configure(llm_provider="openai")
    assert llm_provider.get_active_model() == config.DEFAULTS["openai_model"]
    api.configure(llm_provider="ollama")
    assert llm_provider.get_active_model() is None


def test_unknown_provider(api):
    api.configure(llm_provider="skynet")
    with pytest.raises(config.ConfigError, match="skynet.*openrouter"):
        llm_provider.generate_text("Hi")


def test_models_for_texts_are_listed(api):
    names = ["gpt-6-luna", "gpt-image-2.6-flare", "tts-1", "whisper-1", "a-model"]
    api.replies = [(200, {"data": [{"id": name} for name in names]})]
    api.configure(llm_provider="openai", openai_api_key="k")
    assert llm_provider.list_models() == ["a-model", "gpt-6-luna"]
    assert api.requests[0][0] == "/v1/models"

    api.configure(llm_provider="custom", custom_llm_base_url=api.url)
    assert llm_provider.list_models() == sorted(names)

    outputs = {"x/text": ["text"], "x/text:batch": ["text"], "x/image": ["image", "text"]}
    api.replies = [
        (
            200,
            {
                "data": [
                    {"id": name, "architecture": {"output_modalities": modalities}}
                    for name, modalities in outputs.items()
                ]
            },
        )
    ]
    api.configure(llm_provider="openrouter", openrouter_api_key="k")
    assert llm_provider.list_models() == ["x/text"]


def test_rate_limits_and_server_errors_are_retried(api, sleeps):
    api.replies = [
        _error(429, "slow down", headers={"Retry-After": "7"}),
        _error(503, "overloaded"),
        _reply("Hello"),
    ]
    assert llm_provider.generate_text("Hi") == "Hello"
    assert sleeps == [7, 4]


@pytest.mark.parametrize(
    "reply",
    [
        _error(401, "Incorrect API key provided: secret-key"),
        _error(429, "You exceeded your current quota", "insufficient_quota"),
        _error(429, "Daily limit reached", headers={"Retry-After": "3600"}),
        _error(404, "The model does not exist"),
        (301, b"", {"Location": "https://example.com/v1/chat/completions"}),
    ],
    ids=["key", "quota", "long wait", "model", "redirect"],
)
def test_permanent_errors_fail_at_once(api, sleeps, capsys, reply):
    api.replies = [reply]
    with pytest.raises(LLMError) as error:
        llm_provider.generate_text("Hi")

    expected = reply[1]["error"]["message"] if reply[1] else "moved to https://example.com/v1"
    assert expected.replace("secret-key", "***") in str(error.value)
    assert len(api.requests) == 1
    assert sleeps == []
    assert "secret-key" not in str(error.value) + capsys.readouterr().out


def test_masked_key_is_removed_from_errors(api):
    api.replies = [_error(401, "Incorrect API key provided: secr******-key. See the website.")]
    with pytest.raises(LLMError, match=r"provided: \*\*\* See the website"):
        llm_provider.generate_text("Hi")


def test_invalid_key_is_not_part_of_the_error(api):
    for key in ("secret\nkey", "secrét-key"):
        api.configure(
            llm_provider="custom",
            custom_llm_base_url=api.url,
            custom_llm_api_key=key,
            custom_llm_model="llama",
        )
        with pytest.raises(LLMError, match="special characters") as error:
            llm_provider.generate_text("Hi")
        assert "secr" not in str(error.value)
    assert api.requests == []


def test_api_that_is_not_running(api, sleeps):
    api.configure(
        llm_provider="custom",
        custom_llm_base_url="http://me:password@127.0.0.1:9/v1",
        custom_llm_model="llama",
    )
    with pytest.raises(LLMError, match="nothing is running at http://127.0.0.1:9") as error:
        llm_provider.generate_text("Hi")
    assert "password" not in str(error.value)
    assert sleeps == []


@pytest.mark.parametrize(
    "reply, message",
    [
        ((200, b"<html></html>"), "invalid response"),
        ((200, {}), "invalid response"),
        ((200, {"error": {"message": "Provider went away"}}), "Provider went away"),
        (_reply(None, error={"message": "Upstream failed"}), "Upstream failed"),
        (_reply(None, message={"content": None, "refusal": "I can't"}), "refused.*I can't"),
        (_reply("", finish_reason="content_filter"), "content filter"),
        (_reply("<think>hm</think>"), "empty reply"),
    ],
)
def test_unusable_responses(api, reply, message):
    api.replies = [reply]
    with pytest.raises(LLMError, match=message):
        llm_provider.generate_text("Hi")


def test_content_parts_are_joined(api):
    api.replies = [_reply([{"type": "text", "text": "Hel"}, {"type": "text", "text": "lo"}])]
    assert llm_provider.generate_text("Hi") == "Hello"


# generate_json


def test_schema_is_sent(api):
    api.replies = [_reply('{"title": "Hi"}')]
    assert llm_provider.generate_json("Name it", SCHEMA) == {"title": "Hi"}

    # Optional properties are not possible in the strict mode
    llm_provider.generate_json("Name it", {**SCHEMA, "required": []})

    formats = [body["response_format"] for _, _, body in api.requests]
    assert [entry["type"] for entry in formats] == ["json_schema", "json_schema"]
    assert [entry["json_schema"]["strict"] for entry in formats] == [True, False]
    assert formats[0]["json_schema"]["schema"] == SCHEMA


def test_lists_are_wrapped_into_an_object(api):
    schema = {"type": "array", "items": {"$ref": "#/$defs/name"}, "$defs": {"name": {"type": "string"}}}
    api.replies = [_reply('{"result": ["a"]}'), _reply('Sure! [1]:\n```json\n["a", "b"]\n```')]

    assert llm_provider.generate_json("List", schema) == ["a"]
    assert llm_provider.generate_json("List", schema) == ["a", "b"]

    sent = api.requests[0][2]["response_format"]["json_schema"]["schema"]
    assert sent["type"] == "object"
    assert sent["$defs"] == {"name": {"type": "string"}}


def test_model_without_schema_support_gets_it_in_the_prompt(api):
    unsupported = _error(400, "This model does not support response format `json_schema`")
    api.replies = [unsupported, _reply('Here it is: {"title": "Hi"} Enjoy!')]

    assert llm_provider.generate_json("Name it", SCHEMA) == {"title": "Hi"}
    assert llm_provider.generate_json("Name it", SCHEMA) == {"title": "Hi"}

    # The second call does not try it again
    assert ["response_format" in body for _, _, body in api.requests] == [True, False, False]
    prompt = api.requests[1][2]["messages"][-1]["content"]
    assert prompt.startswith("Name it") and '"title"' in prompt


def test_other_bad_requests_are_not_blamed_on_the_schema(api):
    api.replies = [_error(400, "The context window is exceeded")]
    with pytest.raises(LLMError, match="context window"):
        llm_provider.generate_json("Name it", SCHEMA)
    assert len(api.requests) == 1


def test_invalid_replies_are_corrected(api):
    api.replies = [
        _reply("I don't know"),
        _reply('{"title": 5}'),
        _reply('{"title": "Hi"}'),
    ]
    assert llm_provider.generate_json("Name it", SCHEMA) == {"title": "Hi"}

    prompts = [body["messages"][-1]["content"] for _, _, body in api.requests]
    assert prompts[0] == "Name it"
    assert "not valid JSON" in prompts[1]
    assert "$.title: 5 is not of type 'string'" in prompts[2]


def test_gives_up_on_invalid_replies(api):
    api.replies = [_reply("{}")]
    with pytest.raises(LLMError, match="after 2 attempts.*'title' is a required property"):
        llm_provider.generate_json("Name it", SCHEMA, attempts=2)
    assert len(api.requests) == 2


if __name__ == "__main__":
    unittest.main()
