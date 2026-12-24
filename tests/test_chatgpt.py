"""Signing in with ChatGPT and using the plan, with a stand-in for OpenAI on this computer."""
import base64
import hashlib
import http.server
import json
import os
import subprocess
import sys
import threading
import time

from urllib.parse import parse_qs, urlencode, urlsplit

import jwt
import pytest
import requests

from cryptography.hazmat.primitives.asymmetric import rsa

from automation_project import SRC_DIR, use_folder

import api_client
import chatgpt
import cli
import config
import llm_provider

from chatgpt import ChatGPTError, Login
from llm_provider import LLMError

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
CLIENT_ID = "oaiapp_1"
SCHEMA = {
    "type": "object", "properties": {"title": {"type": "string"}},
    "required": ["title"], "additionalProperties": False,
}
# From https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations
FORBIDDEN_FIELDS = {
    "background", "conversation", "max_output_tokens", "metadata", "temperature", "top_p",
    "truncation", "user", "previous_response_id",
}


def stream(*events):
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e, ensure_ascii=False)}\n\n" for e in events)


def said(*parts):
    deltas = [{"type": "response.output_text.delta", "delta": part} for part in parts]
    return stream({"type": "response.created"}, *deltas, {"type": "response.completed", "response": {}})


def failed(code, message="Nope"):
    return stream({"type": "response.failed", "response": {"error": {"code": code, "message": message}}})


class FakeOpenAI(http.server.BaseHTTPRequestHandler):
    """The sign-in server and the API. Strict about everything that the documentation asks for."""

    def answer(self, status, body=b"", kind="application/json"):
        data = body if isinstance(body, bytes) else body.encode() if isinstance(body, str) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def is_allowed(self):
        return self.headers["Authorization"] == f"Bearer {self.server.access_token}"

    def do_GET(self):
        if self.path == "/jwks":
            key = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key()))
            self.answer(200, {"keys": [{**key, "kid": "k1", "alg": "RS256", "use": "sig"}]})
        elif self.path == "/v1/models" and self.is_allowed():
            self.answer(200, {"models": self.server.models})
        else:
            self.answer(401, {"detail": "Not allowed"})

    def do_POST(self):
        data = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path == "/v1/responses":
            self.server.payloads.append(json.loads(data))
            if not self.is_allowed():
                self.answer(401, {"error": {"code": "invalid_api_key", "message": "Expired"}})
                return
            replies = self.server.replies
            status, body = replies.pop(0) if len(replies) > 1 else replies[0]
            self.answer(status, body, "text/event-stream" if status == 200 else "application/json")
            return

        form = {name: values[0] for name, values in parse_qs(data.decode()).items()}
        self.server.forms.append((self.path, form))
        if self.server.token_errors:
            self.answer(*self.server.token_errors.pop(0))
        elif self.path == "/revoke":
            self.answer(200)
        else:
            self.answer(*self.server.make_tokens(form))

    def log_message(self, *_):
        pass


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), FakeOpenAI)
        self.url = f"http://127.0.0.1:{self.server_port}"
        self.forms, self.payloads, self.token_errors = [], [], []
        self.replies = [(200, said("Hello"))]
        self.models = [
            {"slug": "gpt-big", "display_name": "Big", "visibility": "list"},
            {"slug": "gpt-hidden", "visibility": "hide"},
            {"slug": "gpt-a", "visibility": "list"},
        ]
        self.access_token = self.refresh_token = ""
        self.scope = chatgpt.SCOPES
        self.claims, self.key, self.count = {}, KEY, 0
        self.query = {}

    def make_tokens(self, form):
        if form["resource"] != "https://api.openai.com/v1":
            return 400, {"error": "invalid_target"}
        if form["grant_type"] == "refresh_token":
            if form["refresh_token"] != self.refresh_token:
                return 400, {"error": "invalid_grant"}
        else:
            digest = hashlib.sha256(form["code_verifier"].encode()).digest()
            challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
            if challenge != self.query["code_challenge"] or form["redirect_uri"] != self.query["redirect_uri"]:
                return 400, {"error": "invalid_grant"}

        self.count += 1
        self.access_token = f"access-{self.count}"
        self.refresh_token = f"refresh-{self.count}"
        claims = {
            "iss": chatgpt.ISSUER, "aud": form["client_id"], "sub": "user-1", "email": "me@example.com",
            "iat": int(time.time()), "exp": int(time.time()) + 3600, "nonce": self.query.get("nonce"),
            **self.claims,
        }
        return 200, {
            "access_token": self.access_token, "refresh_token": self.refresh_token, "expires_in": 3600,
            "token_type": "Bearer", "scope": self.scope,
            "id_token": jwt.encode(claims, self.key, algorithm="RS256", headers={"kid": "k1"}),
        }

    def approve(self, login, **changes):
        """Does what the browser does after the user agreed."""
        self.query = {name: values[0] for name, values in parse_qs(urlsplit(login.url).query).items()}
        values = {"code": "code-1", "state": self.query["state"], "client_id": CLIENT_ID, **changes}
        values = {name: value for name, value in values.items() if value is not None}
        return f"{self.query['redirect_uri']}?{urlencode(values)}"


@pytest.fixture
def openai(tmp_path, monkeypatch):
    use_folder(monkeypatch, tmp_path, llm_provider="chatgpt")
    server = Server()
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    monkeypatch.setattr(chatgpt, "TOKEN_URL", f"{server.url}/token")
    monkeypatch.setattr(chatgpt, "REVOKE_URL", f"{server.url}/revoke")
    monkeypatch.setattr(chatgpt, "JWKS_URL", f"{server.url}/jwks")
    monkeypatch.setattr(chatgpt, "_models", {})
    monkeypatch.setattr(llm_provider, "_without_schema_support", set())
    real_send = chatgpt.send_request

    def send(method, url, *args, **options):
        return real_send(method, url.replace("https://api.openai.com", server.url), *args, **options)

    monkeypatch.setattr(chatgpt, "send_request", send)
    server.folder = tmp_path
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def no_delays(monkeypatch):
    monkeypatch.setattr(api_client.time, "sleep", lambda _: None)


@pytest.fixture
def signed_in(openai):
    login = Login()
    login.finish(openai.approve(login))
    openai.forms.clear()
    return openai


def read_file(server):
    return json.loads((server.folder / ".mp" / "chatgpt.json").read_text())


def change_account(server, **values):
    state = read_file(server)
    state["accounts"][CLIENT_ID].update(values)
    (server.folder / ".mp" / "chatgpt.json").write_text(json.dumps(state))


# --- Signing in ---


def test_the_browser_signs_in(openai):
    config.save_config({"llm_provider": "ollama"})
    assert not chatgpt.get_status()["is_signed_in"]

    login = Login()
    query = {name: values[0] for name, values in parse_qs(urlsplit(login.url).query).items()}
    response = requests.get(openai.approve(login), timeout=5)

    assert (response.status_code, "You are signed in" in response.text) == (200, True)
    assert login.url.startswith("https://auth.openai.com/api/accounts/authorize?")
    assert query["client_id"] == "dynamic_agent_client"
    assert query["agent_name_hint"] == "MoneyPrinterV2"
    assert query["ext_agent_host_id"].startswith("urn:uuid:")
    assert query["redirect_uri"].startswith("http://127.0.0.1:")
    assert query["code_challenge_method"] == "S256"
    assert {"offline_access", "resource.invoke", "chatgpt.tokens.use.direct"} < set(query["scope"].split())
    assert not {"id_token_hint", "login_hint", "prompt"} & set(query)
    # Never the placeholder, that is what the documentation warns about
    assert openai.forms[0][1]["client_id"] == CLIENT_ID

    assert (login.status, login.is_first) == ("done", True)
    status = chatgpt.get_status()
    assert (status["is_signed_in"], status["can_use_plan"], status["email"]) == (True, True, "me@example.com")
    assert config.get_llm_provider() == "chatgpt"
    if os.name != "nt":
        assert (openai.folder / ".mp" / "chatgpt.json").stat().st_mode & 0o777 == 0o600


def test_the_port_is_closed_afterwards(signed_in):
    login = Login()
    address = signed_in.approve(login)
    login.cancel()
    deadline = time.time() + 5
    while time.time() < deadline:
        try:
            requests.get(address, timeout=1)
        except requests.ConnectionError:
            break
        time.sleep(0.05)
    else:
        raise AssertionError("The port is still open")
    with pytest.raises(ChatGPTError, match="cancelled"):
        login.finish(address)


def test_somebody_elses_answer_is_ignored(openai):
    login = Login()
    address = openai.approve(login)

    for wrong in (openai.approve(login, state="other"), "https://example.com/?code=1&state=2", "hello"):
        with pytest.raises(ChatGPTError):
            login.finish(wrong)
    port = urlsplit(address).port
    assert requests.get(f"http://127.0.0.1:{port}/favicon.ico", timeout=5).status_code == 404
    assert requests.get(openai.approve(login, state="other"), timeout=5).status_code == 400

    assert (login.status, openai.forms) == ("waiting", [])
    login.finish(address)
    # Browsers load a page twice, the code only works once
    login.finish(address)
    assert (login.status, len(openai.forms)) == ("done", 1)


@pytest.mark.parametrize("changes, message", [
    ({"error": "access_denied", "code": None}, "declined"),
    ({"error": "server_error", "code": None}, "server_error"),
    ({"client_id": None}, "registration"),
    ({"client_id": "dynamic_agent_client"}, "registration"),
    ({"iss": "https://evil.example"}, "not complete"),
    ({"code": None}, "not complete"),
])
def test_answers_that_cannot_be_used(openai, changes, message):
    login = Login()
    with pytest.raises(ChatGPTError, match=message):
        login.finish(openai.approve(login, **changes))
    assert (login.status, openai.forms, chatgpt.get_status()["is_signed_in"]) == ("failed", [], False)


@pytest.mark.parametrize("claims", [
    {"nonce": "other"}, {"nonce": None}, {"aud": "oaiapp_other"}, {"iss": "https://evil.example"}, {"exp": 1000},
])
def test_an_identity_for_something_else_is_refused(openai, claims):
    openai.claims = claims
    login = Login()
    with pytest.raises(ChatGPTError, match="identity"):
        login.finish(openai.approve(login))
    assert not chatgpt.get_status()["is_signed_in"]


def test_an_identity_with_a_wrong_signature_is_refused(openai):
    openai.key = OTHER_KEY
    login = Login()
    with pytest.raises(ChatGPTError, match="could not be verified"):
        login.finish(openai.approve(login))


def test_without_the_permission_for_the_plan(openai):
    config.save_config({"llm_provider": "ollama"})
    openai.scope = "openid profile email"
    login = Login()
    with pytest.raises(ChatGPTError, match="may not use your ChatGPT plan"):
        login.finish(openai.approve(login))
    assert (chatgpt.get_status()["is_signed_in"], chatgpt.get_status()["can_use_plan"]) == (True, False)
    assert "allow it" in chatgpt.get_problem()
    assert config.get_llm_provider() == "ollama"

    openai.scope = chatgpt.SCOPES
    again = Login(CLIENT_ID)
    assert "prompt=consent" in again.url
    again.finish(openai.approve(again))
    assert chatgpt.get_problem() is None


def test_the_same_account_signs_in_again(signed_in):
    before = read_file(signed_in)
    login = Login(CLIENT_ID)
    query = {name: values[0] for name, values in parse_qs(urlsplit(login.url).query).items()}

    assert query["client_id"] == CLIENT_ID
    assert query["ext_agent_host_id"] == before["host_id"]
    assert query["login_hint"] == "me@example.com"
    assert query["id_token_hint"] == before["accounts"][CLIENT_ID]["id_token"]
    assert "agent_name_hint" not in query and "prompt" not in query

    with pytest.raises(ChatGPTError, match="another account"):
        login.finish(signed_in.approve(login, client_id="oaiapp_2"))
    login = Login(CLIENT_ID)
    signed_in.claims = {"sub": "user-2"}
    with pytest.raises(ChatGPTError, match="another ChatGPT account"):
        login.finish(signed_in.approve(login, client_id=None))
    assert read_file(signed_in) == before

    signed_in.claims = {}
    login = Login(CLIENT_ID)
    login.finish(signed_in.approve(login, client_id=None))
    assert (login.status, login.is_first) == ("done", False)

    with pytest.raises(ChatGPTError, match="not known"):
        Login("oaiapp_9")


def test_signing_out(signed_in, no_delays):
    token = signed_in.refresh_token
    assert chatgpt.sign_out()
    assert signed_in.forms == [("/revoke", {
        "token": token, "token_type_hint": "refresh_token", "client_id": CLIENT_ID,
    })]
    content = (signed_in.folder / ".mp" / "chatgpt.json").read_text()
    assert "access-1" not in content and "refresh-1" not in content and "id_token" not in content
    # The registration is used again
    assert chatgpt.get_status()["accounts"] == [{"id": CLIENT_ID, "email": "me@example.com"}]
    assert "not signed in" in chatgpt.get_problem()

    login = Login(CLIENT_ID)
    login.finish(signed_in.approve(login))
    signed_in.token_errors = [(503, {})] * 3
    assert not chatgpt.sign_out()
    assert not chatgpt.get_status()["is_signed_in"]


# --- The tokens ---


def test_an_old_token_is_renewed_once(signed_in):
    change_account(signed_in, expires_at=time.time() + 30)
    texts = []
    threads = [
        threading.Thread(target=lambda: texts.append(llm_provider.generate_text("Hi", "gpt-big"))) for _ in range(5)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    assert texts == ["Hello"] * 5
    assert signed_in.forms == [("/token", {
        "grant_type": "refresh_token", "client_id": CLIENT_ID, "refresh_token": "refresh-1",
        "resource": "https://api.openai.com/v1",
    })]
    account = read_file(signed_in)["accounts"][CLIENT_ID]
    assert (account["access_token"], account["refresh_token"]) == ("access-2", "refresh-2")
    assert account["expires_at"] > time.time() + 3000


def test_a_token_that_is_refused_is_renewed(signed_in):
    change_account(signed_in, access_token="revoked")
    assert llm_provider.generate_text("Hi", "gpt-big") == "Hello"
    assert [form["grant_type"] for _, form in signed_in.forms] == ["refresh_token"]

    signed_in.replies = [(401, {"error": {"code": "subscription_sharing_invalid_user"}})]
    with pytest.raises(LLMError, match="did not accept the account"):
        llm_provider.generate_text("Hi", "gpt-big")


def test_an_ended_session(signed_in):
    change_account(signed_in, expires_at=0, refresh_token="used before")
    with pytest.raises(LLMError, match="session has ended.*chatgpt login"):
        llm_provider.generate_text("Hi", "gpt-big")
    assert not chatgpt.get_status()["is_signed_in"]
    assert chatgpt.get_status()["accounts"]


def test_a_problem_of_the_server_does_not_sign_out(signed_in, no_delays):
    change_account(signed_in, expires_at=time.time() + 30)
    signed_in.token_errors = [(503, {})] * 3
    # Still valid for a moment
    assert llm_provider.generate_text("Hi", "gpt-big") == "Hello"

    change_account(signed_in, expires_at=0)
    signed_in.token_errors = [(503, {})] * 3
    with pytest.raises(LLMError, match="HTTP 503"):
        llm_provider.generate_text("Hi", "gpt-big")
    assert llm_provider.generate_text("Hi", "gpt-big") == "Hello"


# --- Writing texts ---


def test_a_text(signed_in):
    signed_in.replies = [(200, said("Grüezi ", "mitenand", " 🐄"))]
    assert llm_provider.generate_text("Say hello", system="Be nice") == "Grüezi mitenand 🐄"

    payload = signed_in.payloads[0]
    assert payload == {
        "model": "gpt-big", "input": [{"role": "user", "content": "Say hello"}],
        "instructions": "Be nice", "store": False, "stream": True,
    }
    assert not FORBIDDEN_FIELDS & set(payload)


def test_json(signed_in):
    signed_in.replies = [(200, said('{"title": ', '"Hi"}'))]
    assert llm_provider.generate_json("Name it", SCHEMA) == {"title": "Hi"}
    assert signed_in.payloads[0]["text"]["format"] == {
        "type": "json_schema", "name": "reply", "strict": True, "schema": SCHEMA,
    }


def test_json_with_a_model_that_knows_no_schemas(signed_in):
    error = {"error": {"code": "subscription_sharing_unsupported_capability", "message": "text.format is not supported"}}
    signed_in.replies = [(400, error), (200, said('{"title": "Hi"}'))]
    assert llm_provider.generate_json("Name it", SCHEMA) == {"title": "Hi"}
    assert llm_provider.generate_json("Name it", SCHEMA) == {"title": "Hi"}
    assert ["text" in payload for payload in signed_in.payloads] == [True, False, False]
    assert "JSON schema" in signed_in.payloads[1]["input"][0]["content"]


def test_models(signed_in):
    assert llm_provider.list_models() == ["gpt-big", "gpt-a"]
    assert llm_provider.find_model() == "gpt-big"
    assert llm_provider.check_llm_provider() is None
    config.save_config({"chatgpt_model": "gpt-a"})
    llm_provider.generate_text("Hi")
    assert signed_in.payloads[0]["model"] == "gpt-a"

    signed_in.models = []
    with pytest.raises(LLMError, match="no models"):
        llm_provider.list_models()


@pytest.mark.parametrize("reply", [
    (429, {"error": {"code": "subscription_sharing_usage_limit_exceeded", "message": "Limit"}}),
    (200, failed("subscription_sharing_usage_limit_exceeded")),
])
def test_the_limit_of_the_plan(signed_in, reply):
    signed_in.replies = [reply]
    with pytest.raises(LLMError, match="usage limit.*https://chatgpt.com/settings/usage"):
        llm_provider.generate_text("Hi", "gpt-big")
    # Another try would not help
    assert len(signed_in.payloads) == 1


@pytest.mark.parametrize("reply, message", [
    ((403, {"error": {"code": "subscription_sharing_user_not_eligible"}}), "may not use its plan"),
    ((403, {"detail": "Your region is not supported"}), "region is not supported"),
    ((200, stream({"type": "response.incomplete", "response": {"incomplete_details": {"reason": "content_filter"}}})), "content_filter"),
    ((200, stream({"type": "response.refusal.delta", "delta": "I will not"}, {"type": "response.completed"})), "refused.*I will not"),
    ((200, stream({"type": "error", "message": "Bad input"})), "Bad input"),
])
def test_other_failures(signed_in, reply, message):
    signed_in.replies = [reply]
    with pytest.raises(LLMError, match=message):
        llm_provider.generate_text("Hi", "gpt-big")
    assert len(signed_in.payloads) == 1


def test_an_answer_that_breaks_off_is_requested_again(signed_in, no_delays):
    partial = stream({"type": "response.output_text.delta", "delta": "Hel"})
    signed_in.replies = [(200, partial), (200, failed("server_error")), (200, said("Hello"))]
    assert llm_provider.generate_text("Hi", "gpt-big") == "Hello"

    signed_in.replies = [(200, partial)]
    with pytest.raises(LLMError, match="broke off"):
        llm_provider.generate_text("Hi", "gpt-big")


def test_not_signed_in(openai):
    for action in (lambda: llm_provider.generate_text("Hi"), llm_provider.list_models, llm_provider.find_model):
        with pytest.raises(LLMError, match="not signed in.*chatgpt login"):
            action()
    assert "not signed in" in llm_provider.check_llm_provider()
    assert openai.payloads == []


# --- The command line ---


def test_commands(signed_in, capsys):
    assert cli.main(["chatgpt", "status", "--json"]) == 0
    output = capsys.readouterr().out
    assert json.loads(output) == {"is_signed_in": True, "email": "me@example.com", "models": ["gpt-big", "gpt-a"]}
    assert cli.main(["chatgpt", "logout"]) == 0
    capsys.readouterr()
    assert cli.main(["chatgpt", "status"]) == 0
    assert "not signed in" in capsys.readouterr().out


def test_signing_in_with_an_address_from_another_computer(openai):
    """The keyboard is read while the browser is waited for, so this needs a real process."""
    script = f"""
import sys
sys.path[:0] = [{SRC_DIR!r}]
import chatgpt, config, cli
config.ROOT_DIR = {str(openai.folder)!r}
for name, path in (("TOKEN_URL", "token"), ("JWKS_URL", "jwks")):
    setattr(chatgpt, name, {openai.url!r} + "/" + path)
sys.exit(cli.main(["chatgpt", "login", "--no-browser"]))
"""
    process = subprocess.Popen(
        [sys.executable, "-u", "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    try:
        for line in process.stdout:
            if "https://auth.openai.com" in line:
                break

        class Shown:
            url = line[line.index("https://"):].strip()

        process.stdin.write(f"what?\n{openai.approve(Shown)}\n")
        process.stdin.flush()
        # The input stays open, like a terminal
        assert process.wait(20) == 0
        output = process.stdout.read()
    finally:
        process.kill()
        process.stdin.close()
        process.stdout.close()
    assert "This is not the address" in output
    assert "Signed in as me@example.com" in output
    assert chatgpt.get_status()["can_use_plan"]
