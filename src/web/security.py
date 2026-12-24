"""
Decides which requests the dashboard answers.

The dashboard can publish videos and holds API keys, but it listens on a port that every
website in the browser of the user can send requests to. So a request must name this
computer as its host (against DNS rebinding), and one that changes something must come
from the dashboard itself and carry the token of this start.
"""
import asyncio
import hmac
import ipaddress
import json
import secrets
import socket
import threading
import time

from contextlib import contextmanager
from typing import Callable, Iterator
from urllib.parse import urlsplit

MIN_PASSWORD_LENGTH = 12

SESSION_SECONDS = 7 * 24 * 60 * 60
MAX_LOGIN_FAILURES = 5
LOGIN_LOCK_SECONDS = 60

# The longest text a user can send is a video description of 5000 characters
MAX_BODY_BYTES = 256 * 1024
BODY_SECONDS = 20

SAFE_METHODS = ("GET", "HEAD")
TOKEN_HEADER = "x-mpv2-token"

# These work without being logged in. They tell nothing except that a login is needed.
PUBLIC_API_PATHS = ("/api/session", "/api/login")

SECURITY_HEADERS = {
    "content-security-policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "media-src 'self'; font-src 'self'; connect-src 'self'; base-uri 'none'; "
        "form-action 'none'; frame-ancestors 'none'"
    ),
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
    "cross-origin-resource-policy": "same-origin",
    "cross-origin-opener-policy": "same-origin",
    "permissions-policy": "camera=(), microphone=(), geolocation=()",
}


class Refused(Exception):
    """Raised for a request that is not answered."""

    def __init__(self, status: int, message: str, code: str = "") -> None:
        """
        Constructor for Refused Class.

        Args:
            status (int): The HTTP status code
            message (str): The reason, shown to the user
            code (str): Tells the page what to do about it: "login" or "token"

        Returns:
            None
        """
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code


def is_local_host(host: str) -> bool:
    """
    Checks if only this computer can reach a server that listens on a host.

    Args:
        host (str): The host name or address

    Returns:
        is_local (bool): True for localhost and loopback addresses
    """
    if host.lower() == "localhost":
        return True

    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def split_host(value: str) -> str:
    """
    Gets the host name from the value of a Host header.

    Args:
        value (str): For example "localhost:8765" or "[::1]:8765"

    Returns:
        host (str): The name in lower case without port and brackets, empty if invalid
    """
    if not value or any(character in value for character in "/@?#\\ ,"):
        return ""

    try:
        parts = urlsplit(f"//{value}")
        # Reading the port raises an error if it is not a number
        _ = parts.port
        return (parts.hostname or "").rstrip(".")
    except ValueError:
        return ""


class Access:
    """
    Knows the token of this start, who is logged in and which hosts are allowed.
    """

    def __init__(self, host: str, get_password: Callable[[], str]) -> None:
        """
        Constructor for Access Class.

        Args:
            host (str): The host the server listens on
            get_password (Callable): Gets the configured password, empty if there is none

        Returns:
            None
        """
        self.token = secrets.token_urlsafe(32)
        self._host = host.strip("[]").lower()
        self._is_local = is_local_host(host)
        self._get_password = get_password
        # When each session ends, and a digest of the password it was started with
        self._sessions: dict[str, tuple[float, bytes]] = {}
        self._digest_key = secrets.token_bytes(32)
        self._failures: dict[str, list[float]] = {}
        self._lock = threading.Lock()
        # Another server the page may play videos from, only used by the hosted version
        self.media_origin = ""

    @property
    def is_local(self) -> bool:
        """
        Tells whether only this computer can reach the dashboard.

        Returns:
            is_local (bool): True if it listens on a loopback address
        """
        return self._is_local

    def is_allowed_host(self, header: str) -> bool:
        """
        Checks a Host header. A website that uses DNS rebinding to reach this server
        still sends its own name.

        Args:
            header (str): The value of the header

        Returns:
            is_allowed (bool): True if it means this server
        """
        name = split_host(header)
        if not name:
            return False
        if is_local_host(name):
            return True
        if self._is_local:
            return False

        try:
            # An address cannot be rebound, only a name can
            ipaddress.ip_address(name)
            return True
        except ValueError:
            pass

        own_name = socket.gethostname().lower()
        return name in {self._host, own_name, f"{own_name.split('.')[0]}.local"}

    def get_cookie_name(self, port: int | None) -> str:
        """
        Gets the name of the session cookie. Browsers share cookies between ports, so two
        dashboards on one computer need different names.

        Args:
            port (int | None): The port of the server

        Returns:
            name (str): The name
        """
        return f"mpv2_session_{port or 80}"

    def is_public(self, path: str) -> bool:
        """
        Checks if a request works without being logged in.

        Args:
            path (str): The path of the request

        Returns:
            is_public (bool): True for logging in, which tells nothing about the user
        """
        return path in PUBLIC_API_PATHS

    def needs_token(self, path: str) -> bool:
        """
        Checks if a request that changes something needs the token of the page.

        Args:
            path (str): The path of the request

        Returns:
            needs_token (bool): False for logging in, the page gets the token with it
        """
        return path != "/api/login"

    def needs_login(self) -> bool:
        """
        Checks if a password is needed.

        Returns:
            needs_login (bool): True if one is configured or others can reach the server
        """
        return not self._is_local or bool(self._get_password())

    def _get_digest(self) -> bytes:
        """
        Gets a digest of the configured password.

        Returns:
            digest (bytes): Only useful to notice that the password is a different one
        """
        password = self._get_password().encode("utf-8", "replace")
        return hmac.digest(self._digest_key, password, "sha256")

    def is_logged_in(self, session_id: str) -> bool:
        """
        Checks a session. It ends with the password it was started with, no matter whether
        that was changed in the dashboard or in config.json.

        Args:
            session_id (str): The value of the session cookie

        Returns:
            is_logged_in (bool): True if the session is valid
        """
        with self._lock:
            end, digest = self._sessions.get(session_id, (0.0, b""))
            return end > time.time() and hmac.compare_digest(digest, self._get_digest())

    def log_in(self, password: str, address: str) -> str:
        """
        Checks a password and starts a session.

        Args:
            password (str): The entered password
            address (str): The address of the client, to slow down guessing

        Returns:
            session_id (str): The value for the session cookie

        Raises:
            Refused: If the password is wrong or there were too many attempts
        """
        now = time.time()
        with self._lock:
            recent = [
                failure
                for failure in self._failures.get(address, [])
                if now - failure < LOGIN_LOCK_SECONDS
            ]
            if len(recent) >= MAX_LOGIN_FAILURES:
                raise Refused(429, "Too many wrong passwords. Wait a minute and try again.")

            expected = self._get_password()
            if not expected or not hmac.compare_digest(
                password.encode("utf-8", "replace"), expected.encode("utf-8", "replace")
            ):
                self._failures[address] = [*recent, now]
                raise Refused(401, "That password is not correct.")

            self._failures.pop(address, None)
            self._sessions = {
                key: session for key, session in self._sessions.items() if session[0] > now
            }
            session_id = secrets.token_urlsafe(32)
            self._sessions[session_id] = (now + SESSION_SECONDS, self._get_digest())
            return session_id

    def log_out(self, session_id: str) -> None:
        """
        Ends a session.

        Args:
            session_id (str): The value of the session cookie

        Returns:
            None
        """
        with self._lock:
            self._sessions.pop(session_id, None)

    @contextmanager
    def keeping_session(self, session_id: str) -> Iterator[None]:
        """
        Keeps the browser logged in that changes the password inside of this block, and
        logs out all others.

        Args:
            session_id (str): The session of the browser, which was checked before

        Returns:
            None
        """
        # Nobody is checked in between, the live updates of the page would stop
        with self._lock:
            before = self._get_digest()
            yield
            after = self._get_digest()
            if after != before:
                session = self._sessions.get(session_id)
                self._sessions = {session_id: (session[0], after)} if session else {}


class Guard:
    """
    ASGI middleware that checks every request and adds the security headers. Written
    without BaseHTTPMiddleware, which does not work well with endless event streams.
    """

    def __init__(self, app, access: Access, max_body_bytes: int = MAX_BODY_BYTES) -> None:
        """
        Constructor for Guard Class.

        Args:
            app (ASGIApp): The application to protect
            access (Access): The rules
            max_body_bytes (int): The largest request

        Returns:
            None
        """
        self._app = app
        self._access = access
        self._max_body_bytes = max_body_bytes

    async def __call__(self, scope, receive, send) -> None:
        """
        Handles a connection.

        Args:
            scope (dict): The ASGI scope
            receive (Callable): Gets the next message of the client
            send (Callable): Sends a message to the client

        Returns:
            None
        """
        if scope["type"] == "lifespan":
            await self._app(scope, receive, send)
            return
        if scope["type"] != "http":
            # There are no websockets here
            await send({"type": "websocket.close", "code": 1008})
            return

        async def send_with_headers(message) -> None:
            if message["type"] == "http.response.start":
                names = {name for name, _ in message.get("headers", [])}
                extra = dict(SECURITY_HEADERS)
                if self._access.media_origin:
                    extra["content-security-policy"] = extra["content-security-policy"].replace(
                        "media-src 'self'", f"media-src 'self' {self._access.media_origin}")
                if b"cache-control" not in names:
                    extra["cache-control"] = "no-cache"
                message["headers"] = [
                    *message.get("headers", []),
                    *((name.encode(), value.encode()) for name, value in extra.items()),
                ]
            await send(message)

        try:
            self._check(scope)
            if scope["method"] not in SAFE_METHODS:
                # Unfinished requests would fill the memory
                async with asyncio.timeout(BODY_SECONDS):
                    receive = await self._read_body(receive)
        except TimeoutError:
            await self._refuse(send_with_headers, Refused(408, "The request took too long. Please try again."))
            return
        except Refused as refusal:
            await self._refuse(send_with_headers, refusal)
            return

        await self._app(scope, receive, send_with_headers)

    def _check(self, scope) -> None:
        """
        Checks where a request comes from.

        Args:
            scope (dict): The ASGI scope. The session ID is added to its state.

        Returns:
            None

        Raises:
            Refused: If the request must not be answered
        """
        headers: dict[str, list[str]] = {}
        for name, value in scope["headers"]:
            headers.setdefault(name.decode("latin-1").lower(), []).append(value.decode("latin-1"))

        def get(name: str) -> str:
            return headers.get(name, [""])[0]

        hosts = headers.get("host", [])
        if len(hosts) != 1 or not self._access.is_allowed_host(hosts[0]):
            raise Refused(
                421, "This address does not belong to the dashboard. Use the one shown in the terminal."
            )

        path = scope["path"]
        is_data = path.startswith(("/api/", "/media/"))
        if is_data and get("sec-fetch-site") in ("cross-site", "same-site"):
            raise Refused(403, "Other websites cannot use the dashboard.")

        session_id = self._read_session(get("cookie"), scope)
        scope.setdefault("state", {})["session_id"] = session_id

        is_public = self._access.is_public(path)
        if (
            is_data
            and not is_public
            and self._access.needs_login()
            and not self._access.is_logged_in(session_id)
        ):
            raise Refused(401, "Log in to continue.", "login")

        if scope["method"] in SAFE_METHODS:
            return

        origin = urlsplit(get("origin"))
        if origin.scheme not in ("http", "https") or origin.netloc.lower() != hosts[0].lower():
            raise Refused(403, "Other websites cannot use the dashboard.")

        if self._access.needs_token(path) and not hmac.compare_digest(
            get(TOKEN_HEADER).encode(), self._access.token.encode()
        ):
            raise Refused(
                403, "The dashboard was restarted. Reload this page and try again.", "token"
            )

        if get("content-type").split(";")[0].strip().lower() != "application/json":
            raise Refused(415, "The dashboard only accepts JSON.")

    def _read_session(self, cookie_header: str, scope) -> str:
        """
        Gets the session ID from the cookies.

        Args:
            cookie_header (str): The value of the Cookie header
            scope (dict): The ASGI scope

        Returns:
            session_id (str): The ID, empty if there is none
        """
        name = self._access.get_cookie_name((scope.get("server") or (None, None))[1])
        # Not with SimpleCookie: other programs on this computer share their cookies with
        # the dashboard, and it gives up on all of them if it does not like one
        for part in cookie_header.split(";"):
            key, _, value = part.partition("=")
            if key.strip() == name:
                return value.strip()

        return ""

    async def _read_body(self, receive):
        """
        Reads a request body, up to a limit.

        Args:
            receive (Callable): Gets the next message of the client

        Returns:
            receive (Callable): Hands the body to the application

        Raises:
            Refused: If the body is too large
        """
        body = b""
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                break
            body += message.get("body", b"")
            if len(body) > self._max_body_bytes:
                raise Refused(413, "That is too much text.")
            if not message.get("more_body"):
                break

        is_delivered = False

        async def replay():
            nonlocal is_delivered
            if not is_delivered:
                is_delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        return replay

    async def _refuse(self, send, refusal: Refused) -> None:
        """
        Answers with an error.

        Args:
            send (Callable): Sends a message to the client
            refusal (Refused): The reason

        Returns:
            None
        """
        body = json.dumps({"error": refusal.message, "code": refusal.code}).encode()
        await send({
            "type": "http.response.start",
            "status": refusal.status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                (b"cache-control", b"no-store"),
            ],
        })
        await send({"type": "http.response.body", "body": body})
