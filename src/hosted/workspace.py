"""One dashboard per user, on top of the same code that a local installation uses."""

import json
import os
import re
import shutil
import sys
import threading
import time

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterator

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

import accounts
import drafts

from cache import get_accounts
from config import DEFAULTS, use_data_dir
from hosted.limits import Limits
from hosted.render import Slots, run_worker
from hosted.store import Store, StoreError
from web import settings
from web.jobs import ACTIVE_STATUSES
from web.security import Access, split_host
from web.server import Dashboard, create_app

# A dashboard nobody looks at is closed after this time
IDLE_SECONDS = 15 * 60

# Failed attempts need far less than a finished video, but not nothing
ATTEMPTS_PER_SHORT = 4

# Free of charge except for the images of Gemini and OpenAI
FIRST_CONFIG = {
    "verbose": False,
    "headless": True,
    "llm_provider": "groq",
    "image_provider": "pexels",
    "tts_provider": "auto",
    "whisper_device": "cpu",
    "whisper_model": "base",
    "threads": 2,
}

# Every open page needs one request for the progress of the jobs
MAX_REQUESTS = 40

GIGABYTE = 1024 ** 3


class HostedAccess(Access):
    """The rules for access if the server is on the internet and has many users."""

    def __init__(self, limits: Limits, store: Store, user_id: str = "") -> None:
        """
        Constructor for HostedAccess Class.

        Args:
            limits (Limits): The settings of the server
            store (Store): The users
            user_id (str): Whose dashboard this is, empty for the pages without a login

        Returns:
            None
        """
        super().__init__("0.0.0.0", lambda: "")
        self._limits = limits
        self._store = store
        self._user_id = user_id

    def is_allowed_host(self, header: str) -> bool:
        return header.lower() == self._limits.host or split_host(header) == split_host(self._limits.host)

    def get_cookie_name(self, port: int | None) -> str:
        # Browsers only accept this prefix over HTTPS and for exactly this host
        return "__Host-mpv2" if self._limits.is_https else "mpv2_hosted"

    def is_public(self, path: str) -> bool:
        # hosted.server only sends what needs no login to the dashboard without a user
        return not self._user_id

    def needs_token(self, path: str) -> bool:
        return bool(self._user_id)

    def needs_login(self) -> bool:
        return True

    def is_logged_in(self, session_id: str) -> bool:
        return bool(self._user_id) and self._store.get_session_user(session_id) == self._user_id

    def log_in(self, password: str, address: str) -> str:
        raise NotImplementedError("Users log in with their email address, see hosted.server")

    def log_out(self, session_id: str) -> None:
        self._store.end_session(session_id)


class DeleteAccountBody(BaseModel):
    password: str = Field(max_length=1000)


class Server:
    """What all dashboards share."""

    def __init__(self, limits: Limits, store: Store) -> None:
        """
        Constructor for Server Class.

        Args:
            limits (Limits): The settings of the server
            store (Store): The users

        Returns:
            None
        """
        self.limits = limits
        self.store = store
        self.renders = Slots(limits.render_slots)
        self.posts = Slots(limits.post_slots)
        self.users_dir = os.path.join(limits.data_dir, "users")
        os.makedirs(self.users_dir, mode=0o700, exist_ok=True)
        # Measured by tidy(), which walks through all files
        self.used_bytes = 0

    def get_folder(self, user_id: str) -> str:
        """
        Gets the folder of a user.

        Args:
            user_id (str): The ID

        Returns:
            path (str): The path, which does not have to exist
        """
        if not re.fullmatch(r"[0-9a-f]{32}", user_id):
            raise ValueError("That is not the ID of a user.")
        return os.path.join(self.users_dir, user_id)

    def create_folder(self, user_id: str) -> None:
        """
        Creates the folder of a user with the first settings, if it does not exist.

        Args:
            user_id (str): The ID

        Returns:
            None
        """
        folder = self.get_folder(user_id)
        # The mode of os.makedirs() is only for the last folder of a path
        os.makedirs(folder, mode=0o700, exist_ok=True)
        for name in (".mp", "output", "Songs"):
            os.makedirs(os.path.join(folder, name), mode=0o700, exist_ok=True)
        path = os.path.join(folder, "config.json")
        if os.path.exists(path):
            return
        config = {key: DEFAULTS[key] for key in settings.HOSTED_KEYS} | FIRST_CONFIG
        with open(os.open(path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600), "w", encoding="utf-8") as file:
            json.dump(config, file, indent=2)

    def is_full(self) -> bool:
        """
        Checks if there is no more room for videos.

        Returns:
            is_full (bool): True if the users have too much, or the disk is almost full
        """
        free = shutil.disk_usage(self.users_dir).free
        return (self.used_bytes >= self.limits.total_gigabytes * GIGABYTE
                or free < self.limits.free_gigabytes * GIGABYTE)

    def measure(self) -> None:
        """
        Adds up the size of all files.

        Returns:
            None
        """
        total = 0
        for folder, _, names in os.walk(self.users_dir):
            for name in names:
                try:
                    total += os.lstat(os.path.join(folder, name)).st_size
                except FileNotFoundError:
                    continue
        self.used_bytes = total


class HostedDashboard(Dashboard):
    """The dashboard of one user. Must be created and used inside of use_data_dir()."""

    def __init__(self, server: Server, user_id: str, on_delete: Callable[[str], None]) -> None:
        """
        Constructor for HostedDashboard Class.

        Args:
            server (Server): What all dashboards share
            user_id (str): The ID of the user
            on_delete (Callable): Gets the ID if the user deletes the account

        Returns:
            None
        """
        super().__init__("0.0.0.0")
        self.server = server
        self.user_id = user_id
        self.folder = server.get_folder(user_id)
        self.access = HostedAccess(server.limits, server.store, user_id)
        self.on_delete = on_delete
        # For hosted.server: requests that are answered right now, and the last one
        self.requests = 0
        self.last_used = time.monotonic()

    def describe_usage(self) -> dict:
        """
        Gets what is left of the limits today.

        Returns:
            usage (dict): Numbers for the page
        """
        limits, store = self.server.limits, self.server.store
        return {
            "shorts_today": store.get_count(self.user_id, "short"),
            "shorts_per_day": limits.shorts_per_day,
            "shorts_kept": limits.shorts_kept,
            "days_kept": limits.days_kept,
            "posts_per_day": limits.posts_per_day,
        }

    def describe_session(self) -> dict:
        user = self.server.store.get_user(self.user_id) or {}
        return {"hosted": {**describe_server(self.server.limits), "email": user.get("email", ""),
                           "usage": self.describe_usage()}}

    def check_new_account(self) -> None:
        maximum = self.server.limits.accounts
        if sum(len(get_accounts(platform)) for platform in accounts.PLATFORMS) >= maximum:
            raise HTTPException(429, f"You can have up to {maximum} accounts here.")

    def check_new_short(self) -> None:
        limits, store = self.server.limits, self.server.store
        active = sum(
            job["kind"] == "create_short" and job["status"] in ACTIVE_STATUSES
            for job in self.jobs.snapshot()
        )
        if active >= limits.shorts_waiting:
            raise HTTPException(429, "You already have Shorts in the queue. Wait until one is finished.")
        if len(drafts.list_drafts()) + active >= limits.shorts_kept:
            raise HTTPException(429, f"There is room for {limits.shorts_kept} Shorts. Download and delete some first.")
        if store.get_count(self.user_id, "short") + active >= limits.shorts_per_day:
            raise HTTPException(429, f"You can make {limits.shorts_per_day} Shorts per day here. "
                                     "The day starts again at midnight UTC.")
        if store.get_count(self.user_id, "attempt") >= limits.shorts_per_day * ATTEMPTS_PER_SHORT:
            raise HTTPException(429, "Too many tries failed today. Check your keys, and try again tomorrow.")
        if store.get_total("short") >= limits.total_shorts_per_day:
            raise HTTPException(503, "The server has made all the Shorts it can today. Please come back tomorrow.")
        if self.server.renders.waiting >= limits.total_waiting:
            raise HTTPException(503, "The queue is full right now. Please try again a little later.")
        if self.server.is_full():
            raise HTTPException(503, "The server has no room for more videos right now. Please try again later.")

    def check_new_post(self) -> None:
        limits = self.server.limits
        if self.server.store.get_count(self.user_id, "post") >= limits.posts_per_day:
            raise HTTPException(429, f"You can write {limits.posts_per_day} posts per day here.")

    def create_short(self, account_id: str, topic: str | None, report: Callable[..., None]) -> dict:
        limits, store = self.server.limits, self.server.store
        is_counted = False

        def on_wait(ahead: int) -> None:
            text = "1 Short is" if ahead == 1 else f"{ahead} Shorts are"
            report("topic", 0.0, f"In the queue, {text} ahead of yours" if ahead else "In the queue, yours is next")

        def on_progress(stage: str, fraction: float, message: str = "") -> None:
            nonlocal is_counted
            # The steps before are only requests to the services of the user
            if stage == "voice" and not is_counted:
                store.count(self.user_id, "short")
                is_counted = True
            report(stage, fraction, message)

        with self.server.renders.take(on_wait):
            store.count(self.user_id, "attempt")
            task = {"kind": "short", "account_id": account_id, "topic": topic, "cores": limits.render_cores}
            try:
                return run_worker(self.folder, task, on_progress, limits.render_minutes)
            except Exception:
                if is_counted:
                    store.count(self.user_id, "short", -1)
                raise

    def write_post(self, account_id: str, report: Callable[..., None]) -> dict:
        def on_wait(_: int) -> None:
            report("writing", 0.0, "In the queue")

        with self.server.posts.take(on_wait):
            self.server.store.count(self.user_id, "post")
            report("writing", 0.0, "Writing a post...")
            task = {"kind": "post", "account_id": account_id, "topic": None, "cores": 1}
            return run_worker(self.folder, task, report, minutes=5)

    def delete_old_drafts(self) -> int:
        """
        Deletes videos that were kept long enough.

        Returns:
            count (int): How many were deleted
        """
        oldest = datetime.now(timezone.utc) - timedelta(days=self.server.limits.days_kept)
        count = 0
        for draft in drafts.list_drafts():
            try:
                is_old = datetime.fromisoformat(draft["created"]) < oldest
            except (TypeError, ValueError):
                is_old = False
            if is_old and not self.jobs.is_draft_busy(draft["id"]):
                drafts.delete_draft(draft["id"])
                count += 1
        return count


def describe_server(limits: Limits) -> dict:
    """
    Gets what everybody may know about the server.

    Args:
        limits (Limits): The settings of the server

    Returns:
        server (dict): For the page
    """
    return {
        "contact": limits.contact,
        "source_url": limits.source_url,
        "shorts_per_day": limits.shorts_per_day,
        "days_kept": limits.days_kept,
    }


def _add_user_routes(app: FastAPI, dashboard: HostedDashboard) -> None:
    """
    Adds what only exists in the hosted version.

    Args:
        app (FastAPI): The application of the dashboard
        dashboard (HostedDashboard): The dashboard

    Returns:
        None
    """

    @app.get("/api/usage")
    def get_usage() -> dict:
        return dashboard.describe_usage()

    @app.post("/api/user/delete")
    def delete_user(body: DeleteAccountBody, request: Request) -> dict:
        user = dashboard.server.store.get_user(dashboard.user_id)
        try:
            dashboard.server.store.check_login(user["email"] if user else "", body.password)
        except StoreError as err:
            raise HTTPException(403, "That password is not correct.") from err
        dashboard.on_delete(dashboard.user_id)
        return {}


class Workspaces:
    """Opens the dashboards of the users and closes them when nobody needs them."""

    def __init__(self, server: Server) -> None:
        """
        Constructor for Workspaces Class.

        Args:
            server (Server): What all dashboards share

        Returns:
            None
        """
        self.server = server
        self.is_stopping: Callable[[], bool] = lambda: False
        self._open: dict[str, tuple[HostedDashboard, FastAPI]] = {}
        self._lock = threading.Lock()

    @contextmanager
    def use(self, user_id: str) -> Iterator[FastAPI | None]:
        """
        Gets the application of a user. Everything inside of this block works with the
        files of this user.

        Args:
            user_id (str): The ID, which must come from a valid session

        Returns:
            app (FastAPI | None): The application, None if the user has too many requests
        """
        folder = self.server.get_folder(user_id)
        with use_data_dir(folder):
            with self._lock:
                if user_id not in self._open:
                    self.server.create_folder(user_id)
                    dashboard = HostedDashboard(self.server, user_id, self.delete)
                    dashboard.is_stopping = lambda: self.is_stopping()
                    app = create_app(dashboard)
                    # The files of the page are at the end and would hide everything after
                    static = app.router.routes.pop()
                    _add_user_routes(app, dashboard)
                    app.router.routes.append(static)
                    self._open[user_id] = (dashboard, app)
                dashboard, app = self._open[user_id]
                dashboard.requests += 1
            try:
                yield app if dashboard.requests <= MAX_REQUESTS else None
            finally:
                with self._lock:
                    dashboard.requests -= 1
                    dashboard.last_used = time.monotonic()

    def close(self, user_id: str, timeout: float) -> None:
        """
        Closes the dashboard of a user and stops the work.

        Args:
            user_id (str): The ID
            timeout (float): How long the running job may take to stop

        Returns:
            None
        """
        with self._lock:
            dashboard, _ = self._open.pop(user_id, (None, None))
        if dashboard:
            dashboard.jobs.close(timeout)

    def close_all(self, timeout: float) -> None:
        """
        Stops all work before the program exits.

        Args:
            timeout (float): How long all running jobs together may take to stop

        Returns:
            None
        """
        with self._lock:
            dashboards = [dashboard for dashboard, _ in self._open.values()]
        for dashboard in dashboards:
            dashboard.jobs.close(0)
        end = time.monotonic() + timeout
        for dashboard in dashboards:
            dashboard.jobs.close(max(0.0, end - time.monotonic()))

    def delete(self, user_id: str) -> None:
        """
        Deletes a user with all files.

        Args:
            user_id (str): The ID

        Returns:
            None
        """
        # Without a session, no request can open the dashboard again
        self.server.store.delete_user(user_id)
        self.close(user_id, timeout=20)
        shutil.rmtree(self.server.get_folder(user_id), ignore_errors=True)

    def tidy(self) -> None:
        """
        Closes unused dashboards, and deletes old videos and folders without a user.

        Returns:
            None
        """
        now = time.monotonic()
        with self._lock:
            unused = [
                user_id for user_id, (dashboard, _) in self._open.items()
                if dashboard.requests == 0 and now - dashboard.last_used > IDLE_SECONDS
                and not any(job["status"] in ACTIVE_STATUSES for job in dashboard.jobs.snapshot())
            ]
            closed = [self._open.pop(user_id)[0] for user_id in unused]
        for dashboard in closed:
            dashboard.jobs.close(1)

        known = {user["id"] for user in self.server.store.list_users()}
        for user_id in os.listdir(self.server.users_dir):
            try:
                folder = self.server.get_folder(user_id)
                if user_id not in known:
                    # Only a crash in the middle of delete() leaves one behind
                    shutil.rmtree(folder, ignore_errors=True)
                    continue
                if os.listdir(os.path.join(folder, "output")):
                    self._delete_old_drafts(user_id, folder)
            except (OSError, ValueError, drafts.DraftError) as err:
                print(f"Could not tidy up {user_id}: {err}", file=sys.stderr)
        self.server.store.tidy()
        self.server.measure()

    def _delete_old_drafts(self, user_id: str, folder: str) -> None:
        """
        Deletes the old videos of one user.

        Args:
            user_id (str): The ID
            folder (str): The folder of the user

        Returns:
            None
        """
        with self._lock:
            dashboard = self._open.get(user_id, (None, None))[0]
        with use_data_dir(folder):
            (dashboard or HostedDashboard(self.server, user_id, self.delete)).delete_old_drafts()
