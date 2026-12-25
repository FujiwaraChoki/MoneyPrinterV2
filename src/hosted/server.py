"""
The server of the hosted version.

Requests without a login only reach a small application with the page, signing up and
logging in. All others go to the dashboard of the user their session belongs to.
"""

import asyncio
import ctypes
import ipaddress
import json
import os
import re
import sys
import threading
import traceback

import uvicorn

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.requests import ClientDisconnect

from config import get_included_services
from hosted.billing import MAX_EVENT_BYTES, Billing, BillingError, StripeSettings
from hosted.limits import Limits
from hosted.mail import Mailer, MailError, write_link_mail
from hosted.rates import DAY
from hosted.storage import Storage
from hosted.store import SESSION_SECONDS, Store, StoreError, clean_email, get_mailbox
from hosted.workspace import HostedAccess, Server, Workspaces, describe_server
from web.security import BODY_SECONDS, Guard
from web.server import STATIC_DIR, _add_error_handlers

# These work without a login, also for somebody who is logged in
PUBLIC_PATHS = ("/api/login", "/api/link", "/api/password", "/api/health")

# Where Stripe sends its messages
EVENT_PATH = "/api/billing/events"

# What visitors see first, and what users see
LANDING_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "landing")
LANDING_PAGE = os.path.join(LANDING_DIR, "index.html")
START_PAGE = os.path.join(LANDING_DIR, "start.html")
APP_PAGE = os.path.join(STATIC_DIR, "index.html")

TIDY_SECONDS = 10 * 60
STOP_SECONDS = 20

MINUTE, HOUR = 60, 60 * 60

# An email address and a password need far less
MAX_BODY_BYTES = 8 * 1024
# Open connections, most of them wait for news about the jobs
MAX_CONNECTIONS = 1000

PR_SET_DUMPABLE = 4


class LoginBody(BaseModel):
    email: str = Field(max_length=300)
    password: str = Field(max_length=1000)


class LinkBody(BaseModel):
    email: str = Field(max_length=300)


class PasswordBody(BaseModel):
    token: str = Field(max_length=200)
    password: str = Field(max_length=1000)


def describe_cost(price: dict | None, shorts_per_day: int, is_included: bool = False) -> tuple[str, str]:
    """
    Writes what the first page says about the price.

    Args:
        price (dict | None): See Billing.describe_price(), None if everything is free
        shorts_per_day (int): The limit per user
        is_included (bool): Whether the operator pays for texts and images

    Returns:
        texts (tuple[str, str]): The short and the full version
    """
    if is_included:
        short = full = "Scripts, pictures and voices are included."
    else:
        short = "You bring your own keys for texts and pictures, free ones are enough."
        full = ("Texts and pictures come from services you connect with your own keys. "
                "Groq and Pexels give you keys for free.")
    if price is None:
        return f"Free, up to {shorts_per_day} Shorts a day. {short}", f"Nothing. {full}"
    cost = f"{price['text']} a {price['interval']}" if price["text"] else "A subscription"
    if price["text"] and price["has_tax"]:
        cost += " plus tax"
    return (
        f"{cost} for {price['shorts']} Shorts. Cancel anytime. {short}",
        f"{cost} for {price['shorts']} Shorts. You can cancel anytime and keep what you paid for until the end of "
        f"the month. {full}",
    )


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


def get_networks(address: str) -> list[tuple[str, int]]:
    """
    Gets the networks an address belongs to. Providers give their customers a lot of IPv6
    addresses, often a /56 or /48.

    Args:
        address (str): What get_address() returned

    Returns:
        networks (list[tuple[str, int]]): The networks, and how much more than a single
            address they may do
    """
    if ":" not in address:
        return [(address, 1)]
    return [(address, 1), *(
        (str(ipaddress.ip_network(address).supernet(new_prefix=size)), factor) for size, factor in ((56, 2), (48, 4))
    )]


def _add_public_routes(
    app: FastAPI, server: Server, mailer: Mailer
) -> None:
    """
    Adds signing up and logging in.

    Args:
        app (FastAPI): The application
        server (Server): What all dashboards share
        mailer (Mailer): Sends the links

    Returns:
        None
    """
    limits, store, rates = server.limits, server.store, server.rates

    def log_in(user_id: str, request: Request) -> JSONResponse:
        # Others who guess passwords for this account do not lock its owner out
        rates.add(f"known {user_id} {get_address(request)}")
        response = JSONResponse({})
        response.set_cookie(
            HostedAccess(limits, store).get_cookie_name(None), store.create_session(user_id),
            max_age=SESSION_SECONDS, path="/", httponly=True, samesite="strict", secure=limits.is_https,
        )
        return response

    @app.get("/api/health")
    async def check_health() -> dict:
        # Not in a thread, they may all be busy
        store.count_users()
        return {"ok": True}

    @app.get("/api/session")
    def get_session() -> JSONResponse:
        return JSONResponse(
            {"needs_login": True, "is_logged_in": False, "token": "",
             "hosted": {**describe_server(server), "email": "", "usage": None}},
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/link")
    def send_link(body: LinkBody, request: Request) -> dict:
        email = clean_email(body.email)
        for network, factor in get_networks(get_address(request)):
            if not (rates.allow(f"link {network}", 5 * factor, HOUR)
                    and rates.allow(f"links {network}", 10 * factor, DAY)):
                raise HTTPException(429, "Too many emails were sent for you. Try again later.")
        # The answer is always the same, so it does not tell who has an account
        user = store.find_user(email)
        if user and user["is_blocked"]:
            return {}
        recipient = user["email"] if user else email
        if not user and store.count_users() >= limits.max_users:
            raise HTTPException(503, "There is no room for new accounts right now.")
        if not rates.allow(f"link {recipient}", 3, HOUR):
            return {}
        # Two limits, so that many who sign up do not keep users from a new password
        if not rates.allow("link to a user" if user else "link to somebody new", limits.emails_per_day, DAY):
            raise HTTPException(503, "No more emails can be sent today. Please try again tomorrow.")

        url = f"{limits.public_url}/app#/password/{store.create_link(recipient)}"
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
        return log_in(user_id, request)

    @app.post("/api/login")
    def check_login(body: LoginBody, request: Request) -> JSONResponse:
        address, mailbox = get_address(request), get_mailbox(body.email.strip().lower())
        user = store.find_user(mailbox)
        # Counted before the password is checked, which takes a while, and only kept if it is wrong
        keys = [(f"login {network}", 10 * factor, 10 * MINUTE) for network, factor in get_networks(address)]
        if not (user and rates.is_over(f"known {user['id']} {address}", 1, 30 * DAY)):
            keys.append((f"login {mailbox}", 100, HOUR))
        if not all([rates.allow(*key) for key in keys]):
            raise HTTPException(429, "Too many wrong passwords. Wait a while, or use the link for a forgotten one.")
        try:
            user_id = store.check_login(body.email, body.password)
        except StoreError as err:
            raise HTTPException(401, str(err)) from err
        for key, _, _ in keys:
            rates.take_back(key)
        return log_in(user_id, request)


class PageFiles:
    """Sends the files of the pages, the texts among them compressed. Videos are compressed already."""

    def __init__(self, directory: str, html: bool = False) -> None:
        """
        Constructor for PageFiles Class.

        Args:
            directory (str): The folder
            html (bool): Whether an address without a file gets the page

        Returns:
            None
        """
        self._files = StaticFiles(directory=directory, html=html)
        self._compressed = GZipMiddleware(self._files, minimum_size=1000, compresslevel=6)

    async def __call__(self, scope, receive, send) -> None:
        """
        Handles a request.

        Args:
            scope (dict): The ASGI scope
            receive (Callable): Gets the next message of the client
            send (Callable): Sends a message to the client

        Returns:
            None
        """
        is_text = scope.get("path", "").endswith((".js", ".css", ".svg", ".ttf"))
        await (self._compressed if is_text else self._files)(scope, receive, send)


class HostedApp:
    """The ASGI application that sends each request to the right place."""

    def __init__(
        self, limits: Limits, mailer: Mailer, storage: Storage | None = None, stripe: StripeSettings | None = None
    ) -> None:
        """
        Constructor for HostedApp Class.

        Args:
            limits (Limits): The settings of the server
            mailer (Mailer): Sends the links
            storage (Storage | None): Where finished videos are kept, None for the disk
            stripe (StripeSettings | None): For subscriptions, None if everything is free

        Returns:
            None
        """
        os.makedirs(limits.data_dir, exist_ok=True)
        self.store = Store(os.path.join(limits.data_dir, "users.db"))
        self._billing = Billing(stripe, limits, self.store) if stripe else None
        self.workspaces = Workspaces(Server(limits, self.store, storage, self._billing))
        self._access = HostedAccess(limits, self.store, media_origin=self.workspaces.server.media_origin)

        self._public = FastAPI(title="MoneyPrinter", docs_url=None, redoc_url=None, openapi_url=None)
        self._public.add_middleware(Guard, access=self._access, max_body_bytes=MAX_BODY_BYTES)
        _add_error_handlers(self._public)
        _add_public_routes(self._public, self.workspaces.server, mailer)
        self._add_pages(limits)
        self._public.mount("/landing", PageFiles(LANDING_DIR), name="landing")
        self._public.mount("/", PageFiles(STATIC_DIR, html=True), name="static")

    def _add_pages(self, limits: Limits) -> None:
        """
        Adds the page for visitors and the one for users.

        Args:
            limits (Limits): The settings of the server

        Returns:
            None
        """

        with open(LANDING_PAGE, encoding="utf-8") as file:
            # Other websites that show a link need the whole address of the picture
            template = file.read().replace('content="/landing/', f'content="{limits.public_url}/landing/')

        # The other services are only a choice for people with their own keys
        is_included = bool(get_included_services())
        for name in ("included", "own keys"):
            kept = r"\1" if (name == "included") == is_included else ""
            template = re.sub(rf"<!--{name}-->(.*?)<!--/{name}-->", kept, template, flags=re.DOTALL)

        def write_landing() -> str:
            billing = self._billing
            lines = describe_cost(billing.describe_price() if billing else None, limits.shorts_per_day, is_included)
            return template.replace("<!--cost-->", lines[0]).replace("<!--cost in full-->", lines[1])

        @self._public.api_route("/", methods=["GET", "HEAD"])
        async def show_start(request: Request) -> Response:
            headers = {"Cache-Control": "no-cache", "Vary": "Cookie"}
            if self.store.get_session_user(self._read_session(request.scope)) is None:
                return HTMLResponse(write_landing(), headers=headers)
            return FileResponse(APP_PAGE, headers=headers)

        @self._public.api_route("/start", methods=["GET", "HEAD"])
        async def show_first_steps() -> FileResponse:
            return FileResponse(START_PAGE, headers={"Cache-Control": "no-cache"})

        @self._public.api_route("/app", methods=["GET", "HEAD"])
        async def show_app() -> FileResponse:
            return FileResponse(APP_PAGE, headers={"Cache-Control": "no-cache"})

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
        if scope["type"] == "http" and path == EVENT_PATH and self._billing:
            await self._take_event(scope, receive, send)
            return
        if scope["type"] == "http" and path.startswith(("/api/", "/media/")) and path not in PUBLIC_PATHS:
            user_id = self.store.get_session_user(self._read_session(scope))
            if user_id is None and path != "/api/session":
                await self._refuse(send, 401, "Log in to continue.", "login")
                return
        if user_id is None:
            await self._public(scope, receive, send)
            return

        with self.workspaces.use(user_id) as (app, dashboard):
            if app is None:
                await self._refuse(send, 429, "Too many open pages. Close some and reload this one.", "busy")
                return
            if path.startswith("/media/") or path == "/api/events":
                await app(scope, receive, send)
                return
            async with dashboard.working:
                await app(scope, receive, send)

    async def _take_event(self, scope, receive, send) -> None:
        """
        Answers a message from Stripe. It has a signature instead of a login.

        Args:
            scope (dict): The ASGI scope
            receive (Callable): Gets the next message of the client
            send (Callable): Sends a message to the client

        Returns:
            None
        """
        request, body = Request(scope, receive), b""
        try:
            async with asyncio.timeout(BODY_SECONDS):
                async for chunk in request.stream():
                    body += chunk
                    if len(body) > MAX_EVENT_BYTES:
                        await self._refuse(send, 413, "This is too large.", "")
                        return
            signature = request.headers.get("stripe-signature", "")
            if not await asyncio.to_thread(self._billing.handle_event, body, signature):
                await self._refuse(send, 400, "This does not come from Stripe.", "")
                return
        except (TimeoutError, ClientDisconnect):
            await self._refuse(send, 408, "The request took too long.", "")
            return
        except BillingError as err:
            # Stripe tries again later
            print(f"Stripe: {err}", file=sys.stderr)
            await self._refuse(send, 500, "Please send this again.", "")
            return
        await JSONResponse({})(scope, receive, send)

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


def serve(
    limits: Limits, mailer: Mailer, storage: Storage | None, stripe: StripeSettings | None, host: str, port: int
) -> None:
    """
    Runs the server until it gets SIGTERM.

    Args:
        limits (Limits): The settings of the server
        mailer (Mailer): Sends the links
        storage (Storage | None): Where finished videos are kept, None for the disk
        stripe (StripeSettings | None): For subscriptions, None if everything is free
        host (str): The address to listen on
        port (int): The port to listen on

    Returns:
        None
    """
    if sys.platform == "linux":
        # A worker has the same user, but must not read the passwords in this process
        ctypes.CDLL(None).prctl(PR_SET_DUMPABLE, 0, 0, 0, 0)
    app = HostedApp(limits, mailer, storage, stripe)
    server = uvicorn.Server(uvicorn.Config(
        app, host=host, port=port, log_level="warning", access_log=False, server_header=False,
        lifespan="off", timeout_graceful_shutdown=3, limit_concurrency=MAX_CONNECTIONS,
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
