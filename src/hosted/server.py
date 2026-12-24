"""
The server of the hosted version.

Requests without a login only reach a small application with the page, signing up and
logging in. All others go to the dashboard of the user their session belongs to.
"""

import ipaddress
import json
import os
import sys
import threading
import time
import traceback

import uvicorn

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from hosted.limits import Limits
from hosted.mail import Mailer, MailError, write_link_mail
from hosted.store import SESSION_SECONDS, Store, StoreError, clean_email
from hosted.workspace import HostedAccess, Server, Workspaces, describe_server
from web.security import Guard
from web.server import STATIC_DIR, _add_error_handlers

# These work without a login, also for somebody who is logged in
PUBLIC_PATHS = ("/api/login", "/api/link", "/api/password", "/api/health")

TIDY_SECONDS = 10 * 60
STOP_SECONDS = 20

MINUTE, HOUR, DAY = 60, 60 * 60, 24 * 60 * 60


class LoginBody(BaseModel):
    email: str = Field(max_length=300)
    password: str = Field(max_length=1000)


class LinkBody(BaseModel):
    email: str = Field(max_length=300)


class PasswordBody(BaseModel):
    token: str = Field(max_length=200)
    password: str = Field(max_length=1000)


class RateLimiter:
    """Counts how often something happened. Forgets everything with a restart."""

    def __init__(self) -> None:
        """
        Constructor for RateLimiter Class.
        """
        self._times: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def is_over(self, key: str, limit: int, seconds: float) -> bool:
        """
        Checks a limit without counting.

        Args:
            key (str): What is counted, e.g. "login 192.0.2.1"
            limit (int): How often it may happen
            seconds (float): In which time

        Returns:
            is_over (bool): True if it happened too often
        """
        with self._lock:
            now = time.monotonic()
            times = [then for then in self._times.get(key, []) if now - then < seconds]
            return len(times) >= limit

    def add(self, key: str) -> None:
        """
        Counts something.

        Args:
            key (str): What is counted

        Returns:
            None
        """
        with self._lock:
            now = time.monotonic()
            if len(self._times) > 20000:
                self._times = {
                    name: times for name, times in self._times.items() if now - times[-1] < DAY
                }
            self._times[key] = [*self._times.get(key, [])[-999:], now]

    def allow(self, key: str, limit: int, seconds: float) -> bool:
        """
        Counts something if that is still allowed.

        Args:
            key (str): What is counted
            limit (int): How often it may happen
            seconds (float): In which time

        Returns:
            is_allowed (bool): False if it happened too often
        """
        if self.is_over(key, limit, seconds):
            return False
        self.add(key)
        return True


def get_address(request: Request) -> str:
    """
    Gets who sent a request. The proxy in front of the server adds the address as the last
    one, everything before can be made up.

    Args:
        request (Request): The request

    Returns:
        address (str): The address. Of IPv6 only the network, one customer has all of it.
    """
    forwarded = request.headers.get("x-forwarded-for", "").rpartition(",")[2].strip()
    text = forwarded or (request.client.host if request.client else "")
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return "unknown"
    if address.version == 6:
        return str(ipaddress.ip_network((address, 64), strict=False))
    return str(address)


def _add_public_routes(app: FastAPI, limits: Limits, store: Store, mailer: Mailer) -> None:
    """
    Adds signing up and logging in.

    Args:
        app (FastAPI): The application
        limits (Limits): The settings of the server
        store (Store): The users
        mailer (Mailer): Sends the links

    Returns:
        None
    """
    rates = RateLimiter()

    def log_in(user_id: str) -> JSONResponse:
        response = JSONResponse({})
        response.set_cookie(
            HostedAccess(limits, store).get_cookie_name(None), store.create_session(user_id),
            max_age=SESSION_SECONDS, path="/", httponly=True, samesite="strict", secure=limits.is_https,
        )
        return response

    @app.get("/api/health")
    def check_health() -> dict:
        store.count_users()
        return {"ok": True}

    @app.get("/api/session")
    def get_session() -> JSONResponse:
        return JSONResponse(
            {"needs_login": True, "is_logged_in": False, "token": "",
             "hosted": {**describe_server(limits), "email": "", "usage": None}},
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/link")
    def send_link(body: LinkBody, request: Request) -> dict:
        email = clean_email(body.email)
        if not rates.allow(f"link {get_address(request)}", 5, HOUR):
            raise HTTPException(429, "Too many emails were sent for you. Try again in an hour.")
        # The answer is always the same, so it does not tell who has an account
        user = store.find_user(email)
        if user and user["is_blocked"]:
            return {}
        recipient = user["email"] if user else email
        if not user and store.count_users() >= limits.max_users:
            raise HTTPException(503, "There is no room for new accounts right now.")
        if not rates.allow(f"link {recipient}", 3, HOUR):
            return {}
        if not rates.allow("link", limits.emails_per_day, DAY):
            raise HTTPException(503, "No more emails can be sent today. Please try again tomorrow.")

        url = f"{limits.public_url}/#/password/{store.create_link(recipient)}"
        try:
            mailer.send(recipient, *write_link_mail(url, is_new=user is None))
        except MailError as err:
            print(f"Could not send an email: {err}", file=sys.stderr)
            raise HTTPException(502, "The email could not be sent. Please try again later.") from err
        return {}

    @app.post("/api/password")
    def set_password(body: PasswordBody, request: Request) -> JSONResponse:
        if not rates.allow(f"password {get_address(request)}", 20, HOUR):
            raise HTTPException(429, "Too many tries. Try again in an hour.")
        user_id, _ = store.use_link(body.token, body.password, limits.max_users)
        return log_in(user_id)

    @app.post("/api/login")
    def check_login(body: LoginBody, request: Request) -> JSONResponse:
        email = body.email.strip().lower()
        keys = ((f"login {get_address(request)}", 10, 10 * MINUTE), (f"login {email}", 100, HOUR))
        if any(rates.is_over(*key) for key in keys):
            raise HTTPException(429, "Too many wrong passwords. Wait ten minutes and try again.")
        try:
            user_id = store.check_login(email, body.password)
        except StoreError as err:
            for key, _, _ in keys:
                rates.add(key)
            raise HTTPException(401, str(err)) from err
        return log_in(user_id)


class HostedApp:
    """The ASGI application that sends each request to the right place."""

    def __init__(self, limits: Limits, mailer: Mailer) -> None:
        """
        Constructor for HostedApp Class.

        Args:
            limits (Limits): The settings of the server
            mailer (Mailer): Sends the links

        Returns:
            None
        """
        os.makedirs(limits.data_dir, exist_ok=True)
        self.store = Store(os.path.join(limits.data_dir, "users.db"))
        self.workspaces = Workspaces(Server(limits, self.store))
        self._access = HostedAccess(limits, self.store)

        self._public = FastAPI(title="MoneyPrinter", docs_url=None, redoc_url=None, openapi_url=None)
        self._public.add_middleware(Guard, access=self._access)
        _add_error_handlers(self._public)
        _add_public_routes(self._public, limits, self.store, mailer)
        self._public.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")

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
        path = scope.get("path", "")
        user_id = None
        if scope["type"] == "http" and path.startswith(("/api/", "/media/")) and path not in PUBLIC_PATHS:
            user_id = self.store.get_session_user(self._read_session(scope))
            if user_id is None and path != "/api/session":
                await self._refuse(send, 401, "Log in to continue.", "login")
                return
        if user_id is None:
            await self._public(scope, receive, send)
            return

        with self.workspaces.use(user_id) as app:
            if app is None:
                await self._refuse(send, 429, "Too many open pages. Close some and reload this one.", "busy")
                return
            await app(scope, receive, send)

    def _read_session(self, scope) -> str:
        """
        Gets the session from the cookies.

        Args:
            scope (dict): The ASGI scope

        Returns:
            session_id (str): The ID, empty if there is none
        """
        name = self._access.get_cookie_name(None)
        for header, value in scope["headers"]:
            if header.lower() == b"cookie":
                for part in value.decode("latin-1").split(";"):
                    key, _, content = part.partition("=")
                    if key.strip() == name:
                        return content.strip()
        return ""

    async def _refuse(self, send, status: int, text: str, code: str) -> None:
        """
        Answers a request that does not reach a dashboard.

        Args:
            send (Callable): Sends a message to the client
            status (int): The HTTP status
            text (str): What the page shows
            code (str): What the page checks

        Returns:
            None
        """
        body = json.dumps({"error": text, "code": code}).encode()
        await send({"type": "http.response.start", "status": status, "headers": [
            (b"content-type", b"application/json"), (b"cache-control", b"no-store"),
            (b"content-length", str(len(body)).encode()),
        ]})
        await send({"type": "http.response.body", "body": body})


def _tidy_regularly(workspaces: Workspaces, is_stopped: threading.Event) -> None:
    """
    Tidies up until the server stops.

    Args:
        workspaces (Workspaces): The dashboards
        is_stopped (threading.Event): Set when the server stops

    Returns:
        None
    """
    while True:
        try:
            workspaces.tidy()
        except Exception:
            # Old videos must not stay forever because of one problem
            traceback.print_exc()
        if is_stopped.wait(TIDY_SECONDS):
            return


def serve(limits: Limits, mailer: Mailer, host: str, port: int) -> None:
    """
    Runs the server until it gets SIGTERM.

    Args:
        limits (Limits): The settings of the server
        mailer (Mailer): Sends the links
        host (str): The address to listen on
        port (int): The port to listen on

    Returns:
        None
    """
    app = HostedApp(limits, mailer)
    server = uvicorn.Server(uvicorn.Config(
        app, host=host, port=port, log_level="warning", access_log=False, server_header=False,
        lifespan="off", timeout_graceful_shutdown=3,
    ))
    app.workspaces.is_stopping = lambda: server.should_exit
    is_stopped = threading.Event()
    threading.Thread(target=_tidy_regularly, args=(app.workspaces, is_stopped), daemon=True).start()
    print(f"MoneyPrinter is running for {limits.public_url}", flush=True)
    try:
        server.run()
    finally:
        is_stopped.set()
        app.workspaces.close_all(STOP_SECONDS)
        app.store.close()
