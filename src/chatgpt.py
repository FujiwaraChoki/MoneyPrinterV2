"""
Sign in with ChatGPT, so that texts are written with the ChatGPT plan of the user.

This is the flow that OpenAI documents for open source apps that run on the computer of
the user: https://developers.openai.com/siwc/token-sharing-open-source
The app registers itself during the first sign-in, so there is no client secret and no API
key. OpenAI only allows texts here, images and voices need another service.
"""
import base64
import hashlib
import hmac
import html
import http.server
import json
import os
import re
import secrets
import sys
import tempfile
import threading
import time
import uuid
import webbrowser

from urllib.parse import parse_qs, urlencode, urlsplit

import requests

import config

from api_client import ApiError, get_json, send_request
from locks import ProcessLock
from status import info, success

ISSUER = "https://auth.openai.com"
AUTHORIZE_URL = f"{ISSUER}/api/accounts/authorize"
TOKEN_URL = f"{ISSUER}/api/accounts/oauth/token"
REVOKE_URL = f"{ISSUER}/api/accounts/oauth/revoke"
JWKS_URL = f"{ISSUER}/.well-known/jwks.json"
API_BASE_URL = "https://api.openai.com/v1"
USAGE_URL = "https://chatgpt.com/settings/usage"

APP_NAME = "MoneyPrinterV2"
# Stands for "register this app", the real client ID comes back with the callback
REGISTRATION_CLIENT_ID = "dynamic_agent_client"
CALLBACK_PATH = "/auth/callback"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
SCOPES = f"openid profile email offline_access resource.invoke {PLAN_SCOPE}"

LOGIN_TIMEOUT = 15 * 60
REQUEST_TIMEOUT = 30
REPLY_TIMEOUT = 600
# A token that is about to expire could do so on its way
REFRESH_MARGIN = 120
MODELS_CACHE_SECONDS = 3600

SIGN_IN_HINT = (
    "Sign in on the Settings page of the dashboard, or with 'python src/cli.py chatgpt login'."
)

# The saved session is over for good. Everything else can be a temporary problem.
ENDED_SESSION_CODES = {
    "invalid_grant",
    "invalid_refresh_token",
    "token_expired",
    "refresh_token_expired",
    "refresh_token_invalidated",
    "refresh_token_reused",
}

# Failures that arrive after the reply has started, and that can be gone a moment later
TEMPORARY_CODES = {
    "server_error",
    "server_is_overloaded",
    "rate_limit_exceeded",
    "subscription_sharing_usage_unavailable",
    "subscription_sharing_user_unavailable",
}

ERROR_MESSAGES = {
    "subscription_sharing_usage_limit_exceeded": (
        "You have reached the usage limit of your ChatGPT plan, or the one you set for "
        f"{APP_NAME}. See {USAGE_URL}"
    ),
    "subscription_sharing_user_not_eligible": (
        "This ChatGPT account may not use its plan in other apps. Use another account, or "
        "choose another llm_provider in config.json."
    ),
    "subscription_sharing_usage_unavailable": (
        "ChatGPT could not check the usage of your plan. Try again later."
    ),
    "subscription_sharing_user_unavailable": "ChatGPT is not available right now. Try again later.",
    "subscription_sharing_invalid_user": f"ChatGPT did not accept the account. {SIGN_IN_HINT}",
    "chatpass_v2_scope_not_authorized": (
        f"{APP_NAME} may not use your ChatGPT plan. {SIGN_IN_HINT}"
    ),
}

_lock = threading.RLock()
# When the models of an account were loaded, and their names
_models: dict[str, tuple[float, list[str]]] = {}


class ChatGPTError(RuntimeError):
    """Raised when ChatGPT cannot be used. The message tells the user why."""

    def __init__(self, message: str, code: str = "", status: int = 0) -> None:
        """
        Constructor.

        Args:
            message (str): The message, without any tokens
            code (str): The error code of OpenAI, if there is one
            status (int): The HTTP status code, 0 if there was no response

        Returns:
            None
        """
        super().__init__(message)
        self.code = code
        self.status = status


# --- The saved accounts ---


def _get_path() -> str:
    """
    Gets the file with the accounts and their tokens.

    Returns:
        path (str): The path, only the current user can read the file
    """
    return os.path.join(config.get_data_dir(), ".mp", "chatgpt.json")


class _Store:
    """
    Reads and changes the saved accounts, while no other thread or process does. A refresh
    token can be used once, so two processes must never renew it at the same time.
    """

    def __enter__(self) -> dict:
        """
        Waits for the file and reads it.

        Returns:
            state (dict): "host_id", "active" (a client ID or empty) and "accounts". It is
                written back at the end if it was changed.
        """
        _lock.acquire()
        self._process_lock = ProcessLock(f"{_get_path()}.lock")
        try:
            self._process_lock.acquire()
            self._state = _read_state()
            self._before = json.dumps(self._state)
        except BaseException:
            self._process_lock.release()
            _lock.release()
            raise
        return self._state

    def __exit__(self, *_) -> None:
        """
        Writes the changes, also if something failed after they were made.
        """
        try:
            if json.dumps(self._state) != self._before:
                _write_state(self._state)
        finally:
            self._process_lock.release()
            _lock.release()


def _read_state() -> dict:
    """
    Reads the file with the accounts.

    Returns:
        state (dict): See _Store. Empty if there is no usable file.
    """
    try:
        with open(_get_path(), "r", encoding="utf-8") as file:
            state = json.load(file)
    except (OSError, ValueError):
        state = None
    if not isinstance(state, dict) or not isinstance(state.get("accounts"), dict):
        state = {}
    return {"host_id": "", "active": "", "accounts": {}, **state}


def _write_state(state: dict) -> None:
    """
    Replaces the file with the accounts.

    Args:
        state (dict): See _Store

    Returns:
        None
    """
    path = _get_path()
    # mkstemp creates files that only the current user can read
    descriptor, temp_path = tempfile.mkstemp(
        prefix="chatgpt.json.", suffix=".tmp", dir=os.path.dirname(path)
    )
    try:
        with open(descriptor, "w", encoding="utf-8") as file:
            json.dump(state, file, indent=2)
            file.flush()
            os.fsync(file.fileno())
        for attempt in range(20):
            try:
                os.replace(temp_path, path)
                return
            except PermissionError:
                # Windows refuses this while another process is reading the file
                if os.name != "nt" or attempt == 19:
                    raise
                time.sleep(0.05)
    except BaseException:
        if os.path.exists(temp_path):
            os.remove(temp_path)
        raise


def get_status() -> dict:
    """
    Gets who is signed in. Contains no tokens.

    Returns:
        status (dict): "is_signed_in", "can_use_plan", "email" of the current account, and
            "accounts" that were used before, as {"id", "email"}
    """
    state = _read_state()
    account = state["accounts"].get(state["active"]) or {}
    is_signed_in = bool(account.get("refresh_token") or account.get("access_token"))
    return {
        "is_signed_in": is_signed_in,
        "can_use_plan": is_signed_in and PLAN_SCOPE in account.get("scopes", []),
        "email": account.get("email", "") if is_signed_in else "",
        "accounts": [
            {"id": client_id, "email": entry.get("email") or "ChatGPT account"}
            for client_id, entry in state["accounts"].items()
        ],
    }


def get_problem() -> str | None:
    """
    Checks if texts can be written with the ChatGPT plan, without sending a request.

    Returns:
        problem (str | None): What to do, or None if nothing is missing
    """
    status = get_status()
    if not status["is_signed_in"]:
        return f"llm_provider is 'chatgpt', but you are not signed in. {SIGN_IN_HINT}"
    if not status["can_use_plan"]:
        return (
            f"llm_provider is 'chatgpt', but {APP_NAME} may not use your ChatGPT plan. "
            f"Sign in again and allow it. {SIGN_IN_HINT}"
        )
    return None


# --- Signing in ---


def _encode(data: bytes) -> str:
    """
    Encodes bytes for a URL.

    Args:
        data (bytes): The bytes

    Returns:
        text (str): Base64 without padding
    """
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _get_oauth_error(response: requests.Response) -> str:
    """
    Gets the code of an error from the sign-in server.

    Args:
        response (requests.Response): The response

    Returns:
        code (str): For example "invalid_grant", or the HTTP status
    """
    try:
        error = response.json().get("error")
    except (ValueError, AttributeError):
        error = None
    if isinstance(error, dict):
        error = error.get("code") or error.get("type")
    # Only a code. A description could repeat what was sent.
    if isinstance(error, str) and re.fullmatch(r"[\w.-]{1,80}", error):
        return error
    return f"HTTP {response.status_code}"


def _post_form(url: str, values: dict, attempts: int = 1) -> requests.Response:
    """
    Sends a form to the sign-in server.

    Args:
        url (str): The URL
        values (dict): The fields
        attempts (int): How often to try if the server has a problem

    Returns:
        response (requests.Response): The successful response

    Raises:
        ChatGPTError: If there is none
    """
    for attempt in range(1, attempts + 1):
        try:
            response = requests.post(
                url,
                data=values,
                timeout=REQUEST_TIMEOUT,
                allow_redirects=False,
                # Without it, requests adds a login from ~/.netrc
                auth=lambda request: request,
            )
        except requests.RequestException as err:
            # The message of the exception could contain what was sent
            problem = ChatGPTError(
                f"The sign-in server of OpenAI did not answer ({type(err).__name__})."
            )
        else:
            if response.status_code == 200:
                return response
            code = _get_oauth_error(response)
            problem = ChatGPTError(
                f"The sign-in server of OpenAI answered with an error: {code}.",
                code=code,
                status=response.status_code,
            )
            if response.status_code < 500:
                break
        if attempt < attempts:
            time.sleep(2 ** (attempt - 1))
    raise problem


def _read_identity(id_token: str, client_id: str, nonce: str) -> dict:
    """
    Checks the ID token and gets who signed in.

    Args:
        id_token (str): The token
        client_id (str): The client ID it must be made for
        nonce (str): The random value of this sign-in

    Returns:
        claims (dict): The verified claims, with at least "sub"

    Raises:
        ChatGPTError: If the token is not from OpenAI or not for this sign-in
    """
    # Takes a moment to load and is only needed here
    import jwt

    try:
        response = requests.get(JWKS_URL, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
        keys = jwt.PyJWKSet.from_dict(response.json())
        key = keys[jwt.get_unverified_header(id_token).get("kid")]
        claims = jwt.decode(
            id_token,
            key,
            algorithms=["RS256"],
            audience=client_id,
            issuer=ISSUER,
            leeway=60,
            options={"require": ["sub", "aud", "iss", "exp", "iat"]},
        )
    except (requests.RequestException, jwt.PyJWTError, ValueError, KeyError) as err:
        raise ChatGPTError(
            f"The identity from OpenAI could not be verified ({type(err).__name__}). Try again."
        ) from None

    if not hmac.compare_digest(str(claims.get("nonce") or ""), nonce):
        raise ChatGPTError("The identity from OpenAI belongs to another sign-in. Try again.")
    return claims


def _make_page(title: str, text: str) -> bytes:
    """
    Creates the page that the browser shows after the sign-in.

    Args:
        title (str): The heading
        text (str): The explanation

    Returns:
        page (bytes): The HTML
    """
    return f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width"><title>{html.escape(title)}</title>
<style>:root{{color-scheme:light dark}}body{{display:grid;place-content:center;min-height:90vh;
margin:0;padding:24px;font:16px/1.5 system-ui,sans-serif;text-align:center}}
h1{{margin:0 0 8px;font-size:24px;font-weight:600}}p{{margin:0;max-width:44ch;opacity:.7}}</style>
<h1>{html.escape(title)}</h1><p>{html.escape(text)}</p></html>""".encode()


class Login:
    """
    One attempt to sign in. The user does it in the browser, which then opens an address
    on this computer with the result.
    """

    def __init__(self, account_id: str | None = None) -> None:
        """
        Starts to wait for the browser. Open the url of this object there.

        Args:
            account_id (str | None): An account from get_status() to use again, None for
                another one

        Raises:
            ChatGPTError: If the account is not known
        """
        self.id = secrets.token_urlsafe(12)
        # "waiting", "done", "failed" or "cancelled"
        self.status = "waiting"
        self.message = ""
        # Whether this app was never connected with the account before
        self.is_first = False
        self._account_id = account_id or ""
        self._state = secrets.token_urlsafe(32)
        self._nonce = secrets.token_urlsafe(32)
        self._verifier = secrets.token_urlsafe(64)
        self._complete_lock = threading.Lock()

        with _Store() as state:
            state["host_id"] = state["host_id"] or f"urn:uuid:{uuid.uuid4()}"
            host_id = state["host_id"]
            account = dict(state["accounts"].get(self._account_id) or {})
        if self._account_id and not account:
            raise ChatGPTError("This ChatGPT account is not known here. Sign in again.")
        self._subject = account.get("subject", "")

        self._server = self._listen()
        port = self._server.server_address[1]
        self._redirect_uri = f"http://127.0.0.1:{port}{CALLBACK_PATH}"
        query = {
            "client_id": self._account_id or REGISTRATION_CLIENT_ID,
            "ext_agent_host_id": host_id,
            "response_type": "code",
            "redirect_uri": self._redirect_uri,
            "scope": SCOPES,
            "resource": API_BASE_URL,
            "state": self._state,
            "nonce": self._nonce,
            "code_challenge_method": "S256",
            "code_challenge": _encode(hashlib.sha256(self._verifier.encode()).digest()),
        }
        if not account:
            query["agent_name_hint"] = APP_NAME
        if account.get("id_token"):
            query["id_token_hint"] = account["id_token"]
        if account.get("email"):
            query["login_hint"] = account["email"]
        if account and PLAN_SCOPE not in account.get("scopes", []):
            # It was declined before, and OpenAI would not ask again
            query["prompt"] = "consent"
        # Can contain the ID token, so it must not be logged
        self.url = f"{AUTHORIZE_URL}?{urlencode(query)}"
        threading.Thread(target=self._wait, daemon=True).start()

    def _listen(self) -> http.server.ThreadingHTTPServer:
        """
        Opens a free port, which only this computer can reach.

        Returns:
            server (http.server.ThreadingHTTPServer): The server
        """
        login = self

        class Handler(http.server.BaseHTTPRequestHandler):
            timeout = 10

            def do_GET(self) -> None:
                if urlsplit(self.path).path != CALLBACK_PATH:
                    self.send_error(404)
                    return
                try:
                    login.finish(self.path)
                except ChatGPTError as err:
                    status, page = 400, _make_page("Not signed in", str(err))
                else:
                    status, page = 200, _make_page(
                        "You are signed in", f"Close this tab and go back to {APP_NAME}."
                    )
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()
                self.wfile.write(page)

            def log_message(self, *_) -> None:
                # The address contains the code
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        server.timeout = 0.25
        return server

    def _wait(self) -> None:
        """
        Answers the browser until the attempt is over.

        Returns:
            None
        """
        deadline = time.monotonic() + LOGIN_TIMEOUT
        with self._server:
            while self.status == "waiting":
                if time.monotonic() > deadline:
                    self._end("failed", "Nobody signed in within 15 minutes. Try again.")
                    break
                self._server.handle_request()

    def _end(self, status: str, message: str = "") -> None:
        """
        Ends the attempt, unless it is over already.

        Args:
            status (str): The new status
            message (str): What happened

        Returns:
            None
        """
        if self.status == "waiting":
            self.message = message
            self.status = status

    def cancel(self) -> None:
        """
        Stops waiting for the browser.

        Returns:
            None
        """
        self._end("cancelled")

    def finish(self, address: str) -> None:
        """
        Uses the address that the browser opened after the sign-in. If the browser runs on
        another computer, it cannot reach this one, but the user can copy the address.

        Args:
            address (str): The address, or the part after the host

        Returns:
            None

        Raises:
            ChatGPTError: If the user is not signed in now. The attempt goes on if the
                address does not belong to it.
        """
        parts = urlsplit(address.strip())
        values = {name: found[0] for name, found in parse_qs(parts.query).items()}
        if parts.path != CALLBACK_PATH or not values.get("state"):
            raise ChatGPTError(
                f"This is not the address of the page after the sign-in. It contains '{CALLBACK_PATH}'."
            )
        if not hmac.compare_digest(values["state"].encode(), self._state.encode()):
            raise ChatGPTError("This address belongs to another sign-in. Start again.")

        with self._complete_lock:
            if self.status == "done":
                # Browsers like to load a page twice
                return
            if self.status != "waiting":
                raise ChatGPTError(self.message or "This sign-in was cancelled. Start again.")
            try:
                self._complete(values)
            except ChatGPTError as err:
                self._end("failed", str(err))
                raise
            except config.ConfigError as err:
                self._end("failed", str(err))
                raise ChatGPTError(str(err)) from err
            self._end("done")

    def _complete(self, values: dict) -> None:
        """
        Gets the tokens and saves the account.

        Args:
            values (dict): The parameters of the address

        Returns:
            None

        Raises:
            ChatGPTError: If the user is not signed in now
        """
        if values.get("error"):
            if values["error"] == "access_denied":
                raise ChatGPTError("The sign-in was declined in the browser.")
            code = re.sub(r"[^\w.-]", "", values["error"])[:80]
            raise ChatGPTError(f"OpenAI could not sign you in: {code}.")
        if values.get("iss", ISSUER) != ISSUER or not values.get("code"):
            raise ChatGPTError("The answer of the sign-in server is not complete. Try again.")

        client_id = values.get("client_id") or self._account_id
        if not client_id or client_id == REGISTRATION_CLIENT_ID:
            raise ChatGPTError("OpenAI did not finish the registration. Try again.")
        if self._account_id and client_id != self._account_id:
            raise ChatGPTError("OpenAI answered for another account. Try again.")

        body = get_json(
            _post_form(
                TOKEN_URL,
                {
                    "grant_type": "authorization_code",
                    "client_id": client_id,
                    "code": values["code"],
                    "code_verifier": self._verifier,
                    "redirect_uri": self._redirect_uri,
                    "resource": API_BASE_URL,
                },
            ),
            "ChatGPT",
        )
        claims = _read_identity(str(body.get("id_token") or ""), client_id, self._nonce)
        if self._subject and claims["sub"] != self._subject:
            raise ChatGPTError("You signed in with another ChatGPT account. Add it as a new one.")

        account = {
            "email": str(claims.get("email") or ""),
            "issuer": ISSUER,
            "subject": claims["sub"],
            "client_id": client_id,
            "id_token": body["id_token"],
        }
        _take_tokens(account, body)
        with _Store() as state:
            self.is_first = client_id not in state["accounts"]
            state["accounts"][client_id] = account
            state["active"] = client_id

        if PLAN_SCOPE not in account["scopes"]:
            raise ChatGPTError(
                f"You are signed in, but {APP_NAME} may not use your ChatGPT plan. "
                "Sign in again and allow it."
            )
        # Whoever signs in wants to use it
        config.save_config({"llm_provider": "chatgpt"})


def _take_tokens(account: dict, body: dict) -> None:
    """
    Puts new tokens into an account.

    Args:
        account (dict): The account, changed in place
        body (dict): The answer of the token server

    Returns:
        None

    Raises:
        ChatGPTError: If there is no token in it
    """
    if not isinstance(body.get("access_token"), str) or not body["access_token"]:
        raise ChatGPTError("OpenAI sent no access. Try again.")

    account["access_token"] = body["access_token"]
    account["expires_at"] = time.time() + float(body.get("expires_in") or 3600)
    if body.get("refresh_token"):
        account["refresh_token"] = body["refresh_token"]
    if body.get("scope") or "scopes" not in account:
        account["scopes"] = sorted(str(body.get("scope") or "").split())


def sign_out() -> bool:
    """
    Ends the session of the current account. The account can sign in again later.

    Returns:
        is_revoked (bool): False if OpenAI could not be told. The user can then remove the
            app in the settings of ChatGPT.
    """
    with _Store() as state:
        account = state["accounts"].get(state["active"]) or {}
        state["active"] = ""
        token = account.get("refresh_token")
        is_revoked = True
        if token:
            try:
                _post_form(
                    REVOKE_URL,
                    {
                        "token": token,
                        "token_type_hint": "refresh_token",
                        "client_id": account["client_id"],
                    },
                    attempts=3,
                )
            except ChatGPTError:
                is_revoked = False
        _forget_tokens(account)
    return is_revoked


def _forget_tokens(account: dict) -> None:
    """
    Removes everything secret from an account.

    Args:
        account (dict): The account, changed in place

    Returns:
        None
    """
    for name in ("access_token", "refresh_token", "id_token", "expires_at"):
        account.pop(name, None)


def sign_in_from_terminal(account_id: str | None = None, open_browser: bool = True) -> None:
    """
    Signs in with the browser and waits for it.

    Args:
        account_id (str | None): An account to use again, see Login
        open_browser (bool): Whether to open the page, otherwise only its address is shown

    Returns:
        None

    Raises:
        ChatGPTError: If the user is not signed in at the end
    """
    login = Login(account_id)
    info("Open this address in your browser and sign in with ChatGPT:", False)
    info(login.url, False)
    info(
        "Is the browser on another computer? Then its last page cannot be loaded. Copy the "
        "address of that page, paste it here and press Enter.",
        False,
    )
    if open_browser:
        threading.Thread(target=webbrowser.open, args=(login.url,), daemon=True).start()

    def read_addresses() -> None:
        # input() would keep stdin locked, and Python crashes if it ends meanwhile
        buffer = b""
        while login.status == "waiting":
            try:
                data = os.read(sys.stdin.fileno(), 65536)
            except (OSError, ValueError, AttributeError):
                return
            if not data:
                return
            *addresses, buffer = (buffer + data).split(b"\n")
            for address in filter(None, (line.decode(errors="replace").strip() for line in addresses)):
                try:
                    login.finish(address)
                except ChatGPTError as err:
                    if login.status == "waiting":
                        info(str(err), False)

    threading.Thread(target=read_addresses, daemon=True).start()
    try:
        while login.status == "waiting":
            time.sleep(0.1)
    finally:
        login.cancel()

    if login.status != "done":
        raise ChatGPTError(login.message or "You are not signed in.")
    success(f"Signed in as {get_status()['email'] or 'your ChatGPT account'}.")
    info(f"Texts are written with your ChatGPT plan now. Manage its usage on {USAGE_URL}", False)


# --- Using the plan ---


def _get_access_token(rejected: str = "") -> str:
    """
    Gets a valid access token, and renews it if needed.

    Args:
        rejected (str): A token that was not accepted

    Returns:
        token (str): The token

    Raises:
        ChatGPTError: If the user has to sign in, or the token cannot be renewed now
    """
    problem = get_problem()
    if problem:
        raise ChatGPTError(problem)

    with _Store() as state:
        account = state["accounts"].get(state["active"]) or {}
        token = account.get("access_token", "")
        seconds_left = account.get("expires_at", 0) - time.time()
        # Another process may have renewed it in the meantime
        if token and token != rejected and seconds_left > REFRESH_MARGIN:
            return token

        try:
            if not account.get("refresh_token"):
                raise ChatGPTError("There is nothing to renew it with.", code="invalid_grant")
            response = _post_form(
                TOKEN_URL,
                {
                    "grant_type": "refresh_token",
                    "client_id": account["client_id"],
                    "refresh_token": account["refresh_token"],
                    "resource": API_BASE_URL,
                },
                attempts=3,
            )
            _take_tokens(account, get_json(response, "ChatGPT"))
        except ChatGPTError as err:
            if err.code in ENDED_SESSION_CODES:
                _forget_tokens(account)
                raise ChatGPTError(f"Your ChatGPT session has ended. {SIGN_IN_HINT}") from err
            if token and token != rejected and seconds_left > 0:
                return token
            raise
        return account["access_token"]


def _send(method: str, path: str, **options) -> requests.Response:
    """
    Sends a request with the plan of the user.

    Args:
        method (str): "GET" or "POST"
        path (str): The path below the base URL
        options: Passed on to send_request

    Returns:
        response (requests.Response): The successful response

    Raises:
        ChatGPTError: If the request fails
    """
    token = _get_access_token()
    for is_last in (False, True):
        try:
            return send_request(method, f"{API_BASE_URL}{path}", "ChatGPT", token, **options)
        except ApiError as err:
            if err.status == 401 and not is_last:
                token = _get_access_token(rejected=token)
                continue
            message = ERROR_MESSAGES.get(err.code, str(err))
            raise ChatGPTError(message, code=err.code, status=err.status) from err
    raise AssertionError("unreachable")


def list_models() -> list[str]:
    """
    Lists the models that the plan of the user offers.

    Returns:
        models (list[str]): The names in the order of OpenAI, the recommended one first

    Raises:
        ChatGPTError: If they cannot be loaded
    """
    body = get_json(_send("GET", "/models", timeout=REQUEST_TIMEOUT, max_attempts=2), "ChatGPT")
    models = [
        model["slug"]
        for model in body.get("models") or []
        if isinstance(model, dict) and model.get("visibility") == "list" and model.get("slug")
    ]
    if not models:
        raise ChatGPTError("ChatGPT offers no models for this account.")
    _models[_read_state()["active"]] = (time.monotonic(), models)
    return models


def get_default_model() -> str:
    """
    Gets the model to use if the user has not chosen one.

    Returns:
        model (str): The name

    Raises:
        ChatGPTError: If the models cannot be loaded
    """
    loaded, models = _models.get(_read_state()["active"], (0.0, []))
    if not models or time.monotonic() - loaded > MODELS_CACHE_SECONDS:
        models = list_models()
    return models[0]


def _read_events(response: requests.Response) -> list[dict]:
    """
    Gets the events from an answer.

    Args:
        response (requests.Response): The answer, a stream of server-sent events

    Returns:
        events (list[dict]): The events
    """
    events = []
    for block in re.split(r"\r?\n\r?\n", response.content.decode("utf-8", errors="replace")):
        data = "\n".join(
            line[5:].removeprefix(" ") for line in block.splitlines() if line.startswith("data:")
        )
        try:
            event = json.loads(data)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def _read_reply(events: list[dict]) -> str:
    """
    Gets the text from the events of an answer.

    Args:
        events (list[dict]): The events

    Returns:
        text (str): The text, can be empty

    Raises:
        ChatGPTError: If the model did not finish its answer
    """
    text = "".join(
        str(event.get("delta") or "")
        for event in events
        if event.get("type") == "response.output_text.delta"
    )
    refusal = "".join(
        str(event.get("delta") or "")
        for event in events
        if event.get("type") == "response.refusal.delta"
    )

    for event in events:
        kind = event.get("type")
        response = event.get("response") if isinstance(event.get("response"), dict) else {}
        if kind in ("response.failed", "error"):
            error = response.get("error") or event.get("error") or event
            code = str(error.get("code") or "")
            message = " ".join(str(error.get("message") or code or "unknown error").split())[:300]
            raise ChatGPTError(ERROR_MESSAGES.get(code, f"ChatGPT: {message}"), code=code)
        if kind == "response.incomplete":
            reason = (response.get("incomplete_details") or {}).get("reason") or "unknown reason"
            raise ChatGPTError(f"ChatGPT stopped before the end of its answer ({reason}).")
        if kind == "response.completed":
            if refusal and not text:
                raise ChatGPTError(f"ChatGPT refused to answer: {refusal[:300]}")
            return text

    raise ChatGPTError("The connection to ChatGPT broke off.", code="server_error")


def generate(
    model: str,
    prompt: str,
    system: str | None = None,
    json_schema: dict | None = None,
    is_strict: bool = False,
) -> str:
    """
    Writes a text with the plan of the user.

    Args:
        model (str): The model
        prompt (str): The prompt
        system (str | None): Instructions that apply to the whole reply
        json_schema (dict | None): The schema that the reply has to follow
        is_strict (bool): Whether the schema meets the rules of the strict mode

    Returns:
        text (str): The raw reply, can be empty

    Raises:
        ChatGPTError: If there is no complete reply
    """
    payload = {
        "model": model,
        "input": [{"role": "user", "content": prompt}],
        # Both are required for the usage of a plan
        "store": False,
        "stream": True,
    }
    if system:
        payload["instructions"] = system
    if json_schema:
        payload["text"] = {
            "format": {
                "type": "json_schema", "name": "reply", "strict": is_strict, "schema": json_schema,
            }
        }

    for attempt in range(1, 4):
        response = _send("POST", "/responses", payload=payload, timeout=REPLY_TIMEOUT)
        try:
            return _read_reply(_read_events(response))
        except ChatGPTError as err:
            if err.code not in TEMPORARY_CODES or attempt == 3:
                raise
            time.sleep(2 ** attempt)
    raise AssertionError("unreachable")
