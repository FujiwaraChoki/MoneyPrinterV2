"""One dashboard per user, on top of the same code that a local installation uses."""

import asyncio
import json
import os
import re
import shutil
import sys
import threading
import time

from contextlib import ExitStack, contextmanager, suppress
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterator
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from pydantic import BaseModel, Field

import accounts
import drafts

from cache import get_accounts
from config import DEFAULTS, use_data_dir
from hosted.billing import Billing, BillingError
from hosted.limits import Limits
from hosted.rates import RateLimiter
from hosted.render import Slots, WorkError, WorkTimeout, run_worker
from hosted.storage import KEY_PATTERN, Storage, StorageError, get_key
from hosted.store import Store, StoreError
from web import settings
from web.jobs import ACTIVE_STATUSES
from web.security import Access, split_host
from web.server import Dashboard, create_app, get_file_name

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
# Requests to the API that are answered at the same time. More of them wait, so that one
# user cannot take all threads of the server.
MAX_WORKING_REQUESTS = 5

# A guess until measure() looks again
VIDEO_BYTES = 30 * 10 ** 6

GIGABYTE = 1024 ** 3


def get_size(path: str) -> int:
    """
    Adds up the size of all files in a folder.

    Args:
        path (str): The folder

    Returns:
        size (int): In bytes
    """
    total = 0
    for folder, _, names in os.walk(path):
        for name in names:
            try:
                total += os.lstat(os.path.join(folder, name)).st_size
            except FileNotFoundError:
                continue
    return total


class HostedAccess(Access):
    """The rules for access if the server is on the internet and has many users."""

    def __init__(self, limits: Limits, store: Store, user_id: str = "", media_origin: str = "") -> None:
        """
        Constructor for HostedAccess Class.

        Args:
            limits (Limits): The settings of the server
            store (Store): The users
            user_id (str): Whose dashboard this is, empty for the pages without a login
            media_origin (str): The server the videos are on, empty if it is this one

        Returns:
            None
        """
        super().__init__("0.0.0.0", lambda: "")
        self._limits = limits
        self._store = store
        self._user_id = user_id
        self.media_origin = media_origin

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

    def __init__(
        self, limits: Limits, store: Store, storage: Storage | None = None, billing: Billing | None = None
    ) -> None:
        """
        Constructor for Server Class.

        Args:
            limits (Limits): The settings of the server
            store (Store): The users
            storage (Storage | None): Where finished videos are kept, None for the disk
            billing (Billing | None): Sells subscriptions, None if everything is free

        Returns:
            None
        """
        self.limits = limits
        self.store = store
        self.storage = storage
        self.billing = billing
        self.rates = RateLimiter()
        self.prepares = Slots(limits.prepare_slots)
        self.renders = Slots(limits.render_slots)
        self.posts = Slots(limits.post_slots)
        self.users_dir = os.path.join(limits.data_dir, "users")
        os.makedirs(self.users_dir, mode=0o700, exist_ok=True)
        # Measured by tidy(), which walks through all files
        self.used_bytes = 0

    @property
    def media_origin(self) -> str:
        """
        Gets the other server that sends the videos.

        Returns:
            origin (str): The address, empty if there is none
        """
        return self.storage.endpoint if self.storage else ""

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
        self.used_bytes = get_size(self.users_dir)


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
        self.access = HostedAccess(server.limits, server.store, user_id, server.media_origin)
        self.on_delete = on_delete
        # Whether the Short that is made right now is one of those of today already
        self._is_counted = False
        self._listing = threading.Lock()
        self.working = asyncio.Semaphore(MAX_WORKING_REQUESTS)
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
            "plan": self.server.billing.describe(self.user_id) if self.server.billing else None,
        }

    def describe_session(self) -> dict:
        user = self.server.store.get_user(self.user_id) or {}
        return {"hosted": {**describe_server(self.server), "email": user.get("email", ""),
                           "usage": self.describe_usage()}}

    def check_new_account(self) -> None:
        maximum = self.server.limits.accounts
        if sum(len(get_accounts(platform)) for platform in accounts.PLATFORMS) >= maximum:
            raise HTTPException(429, f"You can have up to {maximum} accounts here.")

    def _get_paid_month(self) -> int:
        """
        Gets the month that is paid.

        Returns:
            starts (int): When it started, 0 if everything is free

        Raises:
            WorkError: If the user has to subscribe first
        """
        if self.server.billing is None:
            return 0
        period = self.server.billing.get_period(self.user_id)
        if period is None:
            raise WorkError("You need a subscription to make Shorts. Subscribe under Settings.")
        return period["starts"]

    def check_new_short(self) -> None:
        limits, store = self.server.limits, self.server.store
        try:
            month = self._get_paid_month()
        except WorkError as err:
            raise HTTPException(402, str(err)) from err
        active = sum(
            job["kind"] == "create_short" and job["status"] in ACTIVE_STATUSES
            for job in self.jobs.snapshot()
        )
        if active >= limits.shorts_waiting:
            raise HTTPException(429, "You already have Shorts in the queue. Wait until one is finished.")
        if len(drafts.list_drafts()) + active >= limits.shorts_kept:
            raise HTTPException(429, f"There is room for {limits.shorts_kept} Shorts. Download and delete some first.")
        if month and (store.get_period_count(self.user_id, month) + active - self._is_counted
                      >= limits.shorts_per_month):
            raise HTTPException(429, f"You made all {limits.shorts_per_month} Shorts of this month. "
                                     "Under Settings you see when the next one starts.")
        if store.get_count(self.user_id, "short") + active - self._is_counted >= limits.shorts_per_day:
            raise HTTPException(429, f"You can make {limits.shorts_per_day} Shorts per day here. "
                                     "The day starts again at midnight UTC.")
        if store.get_count(self.user_id, "attempt") >= limits.shorts_per_day * ATTEMPTS_PER_SHORT:
            raise HTTPException(429, "Too many tries failed today. Check your keys, and try again tomorrow.")
        if store.get_total("short") >= limits.total_shorts_per_day:
            raise HTTPException(503, "The server has made all the Shorts it can today. Please come back tomorrow.")
        if self.server.prepares.waiting + self.server.renders.waiting >= limits.total_waiting:
            raise HTTPException(503, "The queue is full right now. Please try again a little later.")
        if problem := self._find_missing_room():
            raise HTTPException(503, problem)

    def _find_missing_room(self) -> str:
        """
        Checks if there is room for another video.

        Returns:
            problem (str): What to tell the user, empty if there is room
        """
        limits = self.server.limits
        if len(drafts.list_drafts()) >= limits.shorts_kept or get_size(self.folder) >= limits.user_megabytes * 10 ** 6:
            return "You have no room for more Shorts. Download and delete some first."
        if self.server.is_full():
            return "The server has no room for more videos right now. Please try again later."
        return ""

    @contextmanager
    def listing_models(self) -> Iterator[None]:
        if not self._listing.acquire(blocking=False):
            raise HTTPException(429, "The models are being loaded already.")
        try:
            if not self.server.rates.allow(f"models {self.user_id}", 30, 600):
                raise HTTPException(429, "Too many requests for the models. Try again in ten minutes.")
            yield
        finally:
            self._listing.release()

    def check_new_post(self) -> None:
        limits = self.server.limits
        waiting = sum(job["kind"] == "generate_tweet" and job["status"] == "queued" for job in self.jobs.snapshot())
        if waiting >= 2:
            raise HTTPException(429, "Wait until the other posts are written.")
        if self.server.store.get_count(self.user_id, "post") + waiting >= limits.posts_per_day:
            raise HTTPException(429, f"You can write {limits.posts_per_day} posts per day here.")

    def create_short(self, account_id: str, topic: str | None, report: Callable[..., None]) -> dict:
        limits, store = self.server.limits, self.server.store

        def wait_as(stage: str, fraction: float) -> Callable[[int], None]:
            def on_wait(ahead: int) -> None:
                text = "1 Short is" if ahead == 1 else f"{ahead} Shorts are"
                report(stage, fraction, f"In the queue, {text} ahead of yours" if ahead else "In the queue, yours is next")
            return on_wait

        with self.server.prepares.take(wait_as("topic", 0.0)), ExitStack() as slots:
            # Some time has passed since check_new_short()
            if problem := self._find_missing_room():
                raise WorkError(problem)
            month = self._get_paid_month()
            if not store.reserve(self.user_id, "attempt", limits.shorts_per_day * ATTEMPTS_PER_SHORT, sys.maxsize):
                raise WorkError("Too many tries failed today. Try again tomorrow.")
            if not store.reserve(self.user_id, "short", limits.shorts_per_day, limits.total_shorts_per_day):
                raise WorkError("The Shorts of today are used up. The day starts again at midnight UTC.")
            if month and not store.reserve_period(self.user_id, month, limits.shorts_per_month):
                store.count(self.user_id, "short", -1)
                raise WorkError("The Shorts of this month are used up.")
            self._is_counted = True

            def give_back() -> None:
                store.count(self.user_id, "short", -1)
                if month:
                    store.release_period(self.user_id, month)

            def on_ready() -> int:
                # The slower services of others must not keep the processor waiting
                slots.enter_context(self.server.renders.take(wait_as("images", 1.0)))
                return limits.render_minutes

            is_rendering = False

            def on_progress(stage: str, fraction: float, message: str = "") -> None:
                nonlocal is_rendering
                is_rendering = is_rendering or stage == "voice"
                report(stage, fraction, message)

            task = {"kind": "short", "account_id": account_id, "topic": topic, "cores": limits.render_cores}
            try:
                result = run_worker(self.folder, task, on_progress, limits.prepare_minutes, on_ready)
            except WorkTimeout:
                # Has used the server longer than a finished Short
                raise
            except Exception:
                give_back()
                raise
            except BaseException:
                # Cancelled. That is free as long as only texts and images were made.
                if not is_rendering:
                    give_back()
                raise
            finally:
                self._is_counted = False
                self.server.used_bytes += VIDEO_BYTES

        # The next video can be rendered in the meantime
        self.move_video(result["draft_id"])
        return result

    def move_video(self, draft_id: str) -> None:
        """
        Moves a finished video from the disk to the storage. If that does not work, it is
        shown from the disk, and tidy() tries it again.

        Args:
            draft_id (str): The ID of the draft

        Returns:
            None
        """
        storage = self.server.storage
        if storage is None:
            return
        key = get_key(self.user_id, draft_id)
        try:
            path = drafts.draft_file(draft_id, "video")
            storage.upload(path, key)
            with suppress(FileNotFoundError):
                os.remove(path)
            if drafts.get_draft(draft_id) is None:
                # Deleted in the meantime
                storage.delete(key)
        except drafts.DraftNotFoundError:
            return
        except StorageError as err:
            print(f"Could not move a video to the storage: {err}", file=sys.stderr)

    def send_media(self, draft_id: str, kind: str, is_download: bool) -> Response:
        try:
            return super().send_media(draft_id, kind, is_download)
        except drafts.DraftNotFoundError:
            storage, draft = self.server.storage, drafts.get_draft(draft_id)
            if storage is None or draft is None or kind != "video":
                raise
        url = storage.create_link(get_key(self.user_id, draft_id), get_file_name(draft, kind) if is_download else "")
        return RedirectResponse(url, 302, headers={"Cache-Control": "no-store"})

    def delete_draft(self, draft_id: str) -> None:
        super().delete_draft(draft_id)
        if self.server.storage is None:
            return
        try:
            self.server.storage.delete(get_key(self.user_id, draft_id))
        except StorageError as err:
            # tidy() finds it
            print(f"Could not delete a video in the storage: {err}", file=sys.stderr)

    def write_post(self, account_id: str, report: Callable[..., None]) -> dict:
        def on_wait(_: int) -> None:
            report("writing", 0.0, "In the queue")

        with self.server.posts.take(on_wait):
            if not self.server.store.reserve(self.user_id, "post", self.server.limits.posts_per_day, sys.maxsize):
                raise WorkError("The posts of today are used up. The day starts again at midnight UTC.")
            report("writing", 0.0, "Writing a post...")
            task = {"kind": "post", "account_id": account_id, "topic": None, "cores": 1}
            return run_worker(self.folder, task, report, minutes=2)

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
                self.delete_draft(draft["id"])
                count += 1
        return count


def describe_server(server: Server) -> dict:
    """
    Gets what everybody may know about the server.

    Args:
        server (Server): What all dashboards share

    Returns:
        description (dict): For the page
    """
    limits = server.limits
    return {
        "contact": limits.contact,
        "source_url": limits.source_url,
        "shorts_per_day": limits.shorts_per_day,
        "days_kept": limits.days_kept,
        # None if everything is free
        "price": server.billing.describe_price() if server.billing else None,
        # Who else has the videos, without the part that names the account
        "video_host": ".".join((urlsplit(server.media_origin).hostname or "").split(".")[-2:]),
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

    def refuse(err: BillingError) -> HTTPException:
        print(f"Stripe: {err}", file=sys.stderr)
        return HTTPException(502, "The payment service did not answer as expected. Nothing was changed. "
                                  "Please try again in a minute.")

    @app.get("/api/usage")
    def get_usage() -> dict:
        return dashboard.describe_usage()

    @app.post("/api/user/delete")
    def delete_user(body: DeleteAccountBody, request: Request) -> dict:
        user = dashboard.server.store.get_user(dashboard.user_id)
        if not dashboard.server.rates.allow(f"delete {dashboard.user_id}", 5, 3600):
            raise HTTPException(429, "Too many wrong passwords. Try again in an hour.")
        try:
            dashboard.server.store.check_login(user["email"] if user else "", body.password)
        except StoreError as err:
            raise HTTPException(403, "That password is not correct.") from err
        try:
            dashboard.on_delete(dashboard.user_id)
        except BillingError as err:
            raise refuse(err) from err
        return {}

    billing = dashboard.server.billing
    if billing is None:
        return

    def limit() -> None:
        if not dashboard.server.rates.allow(f"billing {dashboard.user_id}", 30, 3600):
            raise HTTPException(429, "Too many tries. Try again in an hour.")

    @app.post("/api/billing/checkout")
    def subscribe() -> dict:
        limit()
        try:
            return {"url": billing.start_checkout(dashboard.user_id)}
        except BillingError as err:
            raise refuse(err) from err

    @app.post("/api/billing/portal")
    def manage() -> dict:
        limit()
        try:
            return {"url": billing.open_portal(dashboard.user_id)}
        except BillingError as err:
            raise refuse(err) from err

    @app.post("/api/billing/refresh")
    def refresh() -> dict:
        # Somebody comes back from Stripe, maybe before the event does
        limit()
        try:
            billing.confirm(dashboard.user_id)
            billing.refresh(dashboard.user_id)
        except BillingError as err:
            raise refuse(err) from err
        return dashboard.describe_usage()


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
    def use(self, user_id: str) -> Iterator[tuple[FastAPI | None, HostedDashboard]]:
        """
        Gets the application of a user. Everything inside of this block works with the
        files of this user.

        Args:
            user_id (str): The ID, which must come from a valid session

        Returns:
            app (FastAPI | None): The application, None if the user has too many requests
            dashboard (HostedDashboard): The dashboard behind it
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
                yield (app if dashboard.requests <= MAX_REQUESTS else None), dashboard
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
        Deletes a user with all files, and ends the subscription.

        Args:
            user_id (str): The ID

        Returns:
            None

        Raises:
            BillingError: If the subscription could not be ended. Then nothing is deleted.
        """
        if self.server.billing:
            # First, nobody may pay for an account that is gone
            self.server.billing.end(user_id)
        # Without a session, no request can open the dashboard again
        self.server.store.delete_user(user_id)
        self.close(user_id, timeout=20)
        shutil.rmtree(self.server.get_folder(user_id), ignore_errors=True)
        if self.server.storage:
            try:
                for key in list(self.server.storage.list_keys(f"shorts/{user_id}/")):
                    self.server.storage.delete(key)
            except StorageError as err:
                # tidy() finds them
                print(f"Could not delete the videos of a user in the storage: {err}", file=sys.stderr)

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
        self._delete_lost_videos()
        if self.server.billing:
            self.server.billing.tidy()
        self.server.store.tidy()
        self.server.measure()

    def _delete_lost_videos(self) -> None:
        """
        Deletes videos in the storage that belong to no draft anymore.

        Returns:
            None
        """
        # Without any user, this may be a server that was set up again and lost its disk
        if self.server.storage is None or not self.server.store.count_users():
            return
        try:
            for key in list(self.server.storage.list_keys()):
                match = KEY_PATTERN.fullmatch(key)
                # The draft is always there before its video is uploaded
                if match and not os.path.isdir(os.path.join(self.server.get_folder(match[1]), "output", match[2])):
                    self.server.storage.delete(key)
        except StorageError as err:
            print(f"Could not tidy up the storage: {err}", file=sys.stderr)

    def _delete_old_drafts(self, user_id: str, folder: str) -> None:
        """
        Deletes the old videos of one user, and moves those that are still on the disk.

        Args:
            user_id (str): The ID
            folder (str): The folder of the user

        Returns:
            None
        """
        with self._lock:
            dashboard = self._open.get(user_id, (None, None))[0]
        with use_data_dir(folder):
            dashboard = dashboard or HostedDashboard(self.server, user_id, self.delete)
            dashboard.delete_old_drafts()
            if self.server.storage:
                for draft in drafts.list_drafts():
                    dashboard.move_video(draft["id"])
