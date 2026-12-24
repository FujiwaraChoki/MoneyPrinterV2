import asyncio
import contextlib
import importlib
import json
import mimetypes
import os
import re
import signal
import socket
import sys
import threading
import webbrowser

from datetime import datetime
from typing import Callable, Iterator, Literal

import uvicorn

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import accounts
import chatgpt
import drafts
import scheduler
import schedules

from cache import get_account, get_accounts
from config import ConfigError, get_included_services, get_llm_provider, is_hosted
from status import info, success, warning
from web import account_forms, settings
from web.jobs import Job, JobError, JobQueue
from web.security import (
    MIN_PASSWORD_LENGTH,
    SESSION_SECONDS,
    Access,
    Guard,
    Refused,
    is_local_host,
)

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

# How often the event stream looks for changes, and how often it proves to be alive
EVENT_INTERVAL_SECONDS = 0.2
EVENT_HEARTBEAT_SECONDS = 15

# How long a video that is being generated gets to stop when the dashboard is closed
STOP_TIMEOUT_SECONDS = 20

# X counts links and some characters differently, see classes/Twitter.py. This only
# keeps nonsense out.
MAX_POST_CHARACTERS = 2000

# Windows reads these from the registry, where other programs like to break them
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("font/woff2", ".woff2")


class DashboardError(RuntimeError):
    """Raised when the dashboard cannot be started. The message tells the user why."""


class LoginBody(BaseModel):
    password: str = Field(max_length=1000)


class ShortBody(BaseModel):
    account_id: str = Field(max_length=100)
    topic: str = Field(default="", max_length=2000)


class DraftBody(BaseModel):
    title: str | None = Field(default=None, max_length=1000)
    description: str | None = Field(default=None, max_length=20000)
    tags: list[str] | None = Field(default=None, max_length=200)


class PublishDraftBody(BaseModel):
    visibility: Literal["unlisted", "private", "public"]
    # The page asks before it publishes. A request without this was not confirmed.
    confirm: Literal[True]


class GeneratePostBody(BaseModel):
    account_id: str = Field(max_length=100)


class PublishPostBody(BaseModel):
    account_id: str = Field(max_length=100)
    text: str = Field(min_length=1, max_length=MAX_POST_CHARACTERS)
    confirm: Literal[True]


class ScheduleBody(BaseModel):
    platform: Literal["youtube", "twitter"]
    account_id: str = Field(max_length=100)
    times: list[str] = Field(min_length=1, max_length=24)
    mode: Literal["publish", "draft"] = "publish"


class ScheduleChangeBody(BaseModel):
    times: list[str] | None = Field(default=None, min_length=1, max_length=24)
    mode: Literal["publish", "draft"] | None = None
    enabled: bool | None = None


class ChatGPTLoginBody(BaseModel):
    # An account that was used before, empty for another one
    account_id: str = Field(default="", max_length=200)


class ChatGPTFinishBody(BaseModel):
    address: str = Field(min_length=1, max_length=8000)


class ValuesBody(BaseModel):
    values: dict


def _pipeline():
    """
    Gets the pipeline module. It loads the video and speech libraries, which takes
    seconds, so this only happens once a job needs it.

    Returns:
        pipeline (module): The module
    """
    return importlib.import_module("pipeline")


class Dashboard:
    """
    Everything the routes share: the job queue and the rules for access.
    """

    def __init__(self, host: str = "127.0.0.1") -> None:
        """
        Constructor for Dashboard Class.

        Args:
            host (str): The host the server listens on

        Returns:
            None
        """
        self.jobs = JobQueue(settings.explain)
        self.access = Access(host, self._get_password)
        self.is_stopping: Callable[[], bool] = lambda: False
        # Held from checking a limit until the work is in the queue
        self.adding = threading.Lock()
        # The last attempt to sign in with ChatGPT
        self.chatgpt_login: chatgpt.Login | None = None
        self._last_password = settings.get_password()

    @contextlib.contextmanager
    def listing_models(self) -> Iterator[None]:
        """
        Is entered while the models of a service are requested. The hosted version
        refuses if that happens too often.

        Returns:
            None
        """
        yield

    def _get_password(self) -> str:
        """
        Gets the password. A config.json that was just broken by hand does not open
        the dashboard, the last known password stays valid.

        Returns:
            password (str): The password, empty if none is set
        """
        with contextlib.suppress(ConfigError):
            self._last_password = settings.get_password()

        return self._last_password

    def describe_session(self) -> dict:
        """
        Gets what the page needs to know about where it runs.

        Returns:
            session (dict): "hosted", which is only set in the hosted version
        """
        return {"hosted": None}

    def check_new_account(self) -> None:
        """
        Checks that another account may be added. The hosted version has limits.
        """

    def check_new_short(self) -> None:
        """
        Checks that another Short may be made. The hosted version has limits.
        """

    def create_short(self, account_id: str, topic: str | None, report: Callable[..., None]) -> dict:
        """
        Makes a Short. Runs in the thread of the jobs.

        Args:
            account_id (str): The ID of a YouTube account
            topic (str | None): The topic, None for one that the model finds
            report (Callable): Gets the stage, its fraction and a message

        Returns:
            result (dict): "draft_id" and "title"
        """
        draft = _pipeline().create_short(account_id, topic=topic, on_progress=report)
        return {"draft_id": draft["id"], "title": draft.get("title") or ""}

    def write_post(self, account_id: str, report: Callable[..., None]) -> dict:
        """
        Writes a post for X. Runs in the thread of the jobs.

        Args:
            account_id (str): The ID of an X account
            report (Callable): Gets the stage, its fraction and a message

        Returns:
            result (dict): "text"
        """
        report("writing", 0.0, "Writing a post...")
        return {"text": _pipeline().generate_tweet(account_id)}

    def send_media(self, draft_id: str, kind: str, is_download: bool) -> Response:
        """
        Answers a request for a file of a draft.

        Args:
            draft_id (str): The ID of the draft
            kind (str): "video" or "thumbnail"
            is_download (bool): Whether the browser saves the file instead of showing it

        Returns:
            response (Response): The file. Answers range requests, which browsers need to
                jump inside a video.
        """
        return FileResponse(
            drafts.draft_file(draft_id, kind),
            media_type="video/mp4" if kind == "video" else "image/jpeg",
            filename=get_file_name(self.find_draft(draft_id), kind) if is_download else None,
        )

    def delete_draft(self, draft_id: str) -> None:
        """
        Deletes a draft with its files.

        Args:
            draft_id (str): The ID of the draft

        Returns:
            None
        """
        drafts.delete_draft(draft_id)

    def find_account(self, platform: str, account_id: str) -> dict:
        """
        Gets an account that can be used for a job.

        Args:
            platform (str): "youtube" or "twitter"
            account_id (str): The ID of the account

        Returns:
            account (dict): The account as shown on the page

        Raises:
            HTTPException: If it does not exist or is not complete
        """
        account = get_account(platform, account_id)
        if account is None:
            raise HTTPException(404, "That account no longer exists.")

        described = account_forms.describe_account(platform, account)
        if described["problem"]:
            raise HTTPException(400, f"{described['nickname']}: {described['problem']}")

        return described

    def find_draft(self, draft_id: str) -> dict:
        """
        Gets a draft. If another process crashed while it published the draft, that is
        noticed here.

        Args:
            draft_id (str): The ID of the draft

        Returns:
            draft (dict): The draft

        Raises:
            HTTPException: If it does not exist
        """
        draft = drafts.get_draft(draft_id)
        if draft is not None and draft["status"] == "publishing":
            scheduler.recover_drafts()
            draft = drafts.get_draft(draft_id)
        if draft is None:
            raise HTTPException(404, "This draft no longer exists.")

        return draft

    def submit(self, job: Job) -> dict:
        """
        Queues a job.

        Args:
            job (Job): The job

        Returns:
            job (dict): The queued job
        """
        return self.jobs.submit(job)


def get_file_name(draft: dict, kind: str) -> str:
    """
    Names a file of a draft after its title.

    Args:
        draft (dict): The draft
        kind (str): "video" or "thumbnail"

    Returns:
        name (str): A name that every system accepts
    """
    title = " ".join(re.sub(r"[^\w -]|_", "", draft.get("title") or "").split())
    return f"{title or 'short'}.{'mp4' if kind == 'video' else 'jpg'}"


def _add_error_handlers(app: FastAPI) -> None:
    """
    Makes sure that every error reaches the page as {"error": "a sentence"}.

    Args:
        app (FastAPI): The application

    Returns:
        None
    """

    def answer(status: int, message: str, code: str = "") -> JSONResponse:
        return JSONResponse({"error": settings.redact(message), "code": code}, status)

    @app.exception_handler(HTTPException)
    async def on_http_error(_: Request, err: HTTPException) -> JSONResponse:
        return answer(err.status_code, str(err.detail))

    @app.exception_handler(404)
    async def on_not_found(_: Request, err: Exception) -> JSONResponse:
        detail = getattr(err, "detail", "")
        return answer(404, "There is nothing here." if detail in ("", "Not Found") else detail)

    @app.exception_handler(Refused)
    async def on_refused(_: Request, err: Refused) -> JSONResponse:
        return answer(err.status, err.message, err.code)

    @app.exception_handler(RequestValidationError)
    async def on_invalid(_: Request, err: RequestValidationError) -> JSONResponse:
        names = sorted({str(problem["loc"][-1]) for problem in err.errors() if problem.get("loc")})
        return answer(422, f"Something was not filled in correctly: {', '.join(names)}.")

    @app.exception_handler(JobError)
    async def on_job_error(_: Request, err: JobError) -> JSONResponse:
        return answer(409, str(err))

    @app.exception_handler(drafts.DraftNotFoundError)
    async def on_missing_draft(_: Request, err: drafts.DraftNotFoundError) -> JSONResponse:
        return answer(404, "This draft no longer exists.")

    @app.exception_handler(drafts.DraftError)
    async def on_draft_error(_: Request, err: drafts.DraftError) -> JSONResponse:
        return answer(409, str(err))

    @app.exception_handler(schedules.ScheduleNotFoundError)
    async def on_missing_schedule(_: Request, err: KeyError) -> JSONResponse:
        return answer(404, "This schedule no longer exists.")

    @app.exception_handler(ValueError)
    async def on_value_error(_: Request, err: ValueError) -> JSONResponse:
        return answer(400, str(err))

    @app.exception_handler(chatgpt.ChatGPTError)
    async def on_chatgpt_error(_: Request, err: chatgpt.ChatGPTError) -> JSONResponse:
        return answer(400, str(err))

    @app.exception_handler(ConfigError)
    async def on_config_error(_: Request, err: ConfigError) -> JSONResponse:
        if is_hosted():
            print(f"{type(err).__name__}: {err}", file=sys.stderr)
            return answer(500, "Your settings cannot be read right now.", "config")
        return answer(500, str(err), "config")

    @app.exception_handler(Exception)
    async def on_error(_: Request, err: Exception) -> JSONResponse:
        if is_hosted():
            # The message may tell something about the server. uvicorn logs the error.
            return answer(500, "Something went wrong on our side. Please try again.")
        return answer(500, f"Something went wrong: {str(err) or type(err).__name__}")


def _add_session_routes(app: FastAPI, dashboard: Dashboard) -> None:
    """
    Adds logging in and the live updates.

    Args:
        app (FastAPI): The application
        dashboard (Dashboard): The shared state

    Returns:
        None
    """
    access = dashboard.access

    @app.get("/api/session")
    def get_session(request: Request) -> JSONResponse:
        needs_login = access.needs_login()
        is_logged_in = not needs_login or access.is_logged_in(request.state.session_id)
        return JSONResponse(
            {
                "needs_login": needs_login,
                "is_logged_in": is_logged_in,
                "token": access.token if is_logged_in else "",
                **dashboard.describe_session(),
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/login")
    def log_in(body: LoginBody, request: Request) -> JSONResponse:
        address = request.client.host if request.client else ""
        session_id = access.log_in(body.password, address)
        response = JSONResponse({"token": access.token})
        response.set_cookie(
            access.get_cookie_name((request.scope.get("server") or (None, None))[1]),
            session_id,
            max_age=SESSION_SECONDS,
            httponly=True,
            samesite="strict",
            secure=request.url.scheme == "https",
        )
        return response

    @app.post("/api/logout")
    def log_out(request: Request) -> dict:
        access.log_out(request.state.session_id)
        return {}

    @app.get("/api/events")
    async def stream_events(request: Request) -> StreamingResponse:
        async def events():
            version, quiet_seconds = -1, 0.0
            while not dashboard.is_stopping() and not await request.is_disconnected():
                if access.needs_login() and not access.is_logged_in(request.state.session_id):
                    break
                if dashboard.jobs.version != version:
                    version, quiet_seconds = dashboard.jobs.version, 0.0
                    yield f"event: jobs\ndata: {json.dumps(dashboard.jobs.snapshot())}\n\n"
                elif quiet_seconds >= EVENT_HEARTBEAT_SECONDS:
                    quiet_seconds = 0.0
                    yield ": still here\n\n"
                await asyncio.sleep(EVENT_INTERVAL_SECONDS)
                quiet_seconds += EVENT_INTERVAL_SECONDS

        return StreamingResponse(
            events(), media_type="text/event-stream", headers={"Cache-Control": "no-store"}
        )


def _add_draft_routes(app: FastAPI, dashboard: Dashboard) -> None:
    """
    Adds everything about Shorts.

    Args:
        app (FastAPI): The application
        dashboard (Dashboard): The shared state

    Returns:
        None
    """
    jobs = dashboard.jobs

    def describe(draft: dict) -> dict:
        return {**draft, "is_busy": jobs.is_draft_busy(draft["id"])}

    def refuse_if_busy(draft: dict) -> None:
        if jobs.is_draft_busy(draft["id"]) or draft.get("status") == "publishing":
            raise HTTPException(409, drafts.PUBLISHING_MESSAGE)

    @app.post("/api/jobs/short")
    def create_short(body: ShortBody) -> dict:
        account = dashboard.find_account("youtube", body.account_id)
        topic = body.topic.strip() or None
        job = Job(
            kind="create_short",
            label=topic or "Surprise me",
            work=lambda report: dashboard.create_short(account["id"], topic, report),
            account_id=account["id"],
            account_name=account["nickname"],
        )
        with dashboard.adding:
            dashboard.check_new_short()
            return dashboard.submit(job)

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel_job(job_id: str) -> dict:
        try:
            return jobs.cancel(job_id)
        except KeyError as err:
            raise HTTPException(404, "This job no longer exists.") from err

    @app.get("/api/drafts")
    def list_drafts() -> list[dict]:
        scheduler.recover_drafts()
        return [describe(draft) for draft in drafts.list_drafts()]

    @app.get("/api/drafts/{draft_id}")
    def get_draft(draft_id: str) -> dict:
        return describe(dashboard.find_draft(draft_id))

    @app.patch("/api/drafts/{draft_id}")
    def edit_draft(draft_id: str, body: DraftBody) -> dict:
        refuse_if_busy(dashboard.find_draft(draft_id))
        return describe(drafts.edit_draft(draft_id, **body.model_dump(exclude_none=True)))

    @app.delete("/api/drafts/{draft_id}")
    def delete_draft(draft_id: str) -> dict:
        refuse_if_busy(dashboard.find_draft(draft_id))
        dashboard.delete_draft(draft_id)
        return {}

    @app.get("/media/{draft_id}/{kind}")
    def get_media(draft_id: str, kind: Literal["video", "thumbnail"], download: bool = False) -> Response:
        return dashboard.send_media(draft_id, kind, download)

    if is_hosted():
        # There is no Firefox, users download their videos
        return

    @app.post("/api/drafts/{draft_id}/publish")
    def publish_draft(draft_id: str, body: PublishDraftBody) -> dict:
        before = drafts.get_draft(draft_id) or {}
        draft = dashboard.find_draft(draft_id)
        refuse_if_busy(draft)
        if draft.get("status") == "published":
            raise HTTPException(409, "This Short is already on YouTube.")
        if draft["status"] == "failed" and before.get("status") == "publishing":
            # The page does not show yet that the last try crashed after it was opened
            raise HTTPException(409, draft["error"])
        if not str(draft.get("title") or "").strip():
            raise HTTPException(400, "Give the Short a title first.")
        account = get_account("youtube", draft["account_id"])
        if account is not None:
            accounts.check_firefox_access(account)

        def work(report) -> dict:
            pipeline = _pipeline()

            def on_progress(stage: str, fraction: float, message: str = "") -> None:
                # It can still be cancelled while it waits for something else to finish
                report(stage, fraction, message, can_stop=message == pipeline.WAITING_MESSAGE)

            published = pipeline.publish_draft(
                draft_id, visibility=body.visibility, on_progress=on_progress
            )
            return {
                "draft_id": draft_id,
                "url": published.get("url") or "",
                "warning": published.get("error") or "",
            }

        return dashboard.submit(Job(
            kind="publish_draft",
            label=draft["title"],
            work=work,
            account_id=draft.get("account_id"),
            account_name=draft.get("account_nickname") or "",
            draft_id=draft_id,
            is_stoppable=False,
        ))


def _add_post_routes(app: FastAPI, dashboard: Dashboard) -> None:
    """
    Adds everything about posts for X. The hosted version has none.

    Args:
        app (FastAPI): The application
        dashboard (Dashboard): The shared state

    Returns:
        None
    """

    @app.get("/api/posts")
    def list_posts() -> list[dict]:
        posts = [
            {
                "account_id": account.get("id"),
                "account_name": account.get("nickname") or "",
                "text": str(post.get("content") or ""),
                "date": str(post.get("date") or ""),
            }
            for account in get_accounts("twitter")
            for post in (account.get("posts") or [])[-20:]
        ]

        def get_time(post: dict) -> datetime:
            for pattern in ("%m/%d/%Y, %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
                with contextlib.suppress(ValueError):
                    return datetime.strptime(post["date"][:20].strip(), pattern)
            return datetime.min

        posts.sort(key=get_time, reverse=True)
        for post in posts:
            time = get_time(post)
            post["date"] = time.isoformat() if time != datetime.min else ""
        return posts[:40]

    @app.post("/api/posts/generate")
    def generate_post(body: GeneratePostBody) -> dict:
        account = dashboard.find_account("twitter", body.account_id)
        job = Job(
            kind="generate_tweet",
            label=account["subject"],
            work=lambda report: dashboard.write_post(account["id"], report),
            account_id=account["id"],
            account_name=account["nickname"],
        )
        return dashboard.submit(job)

    @app.post("/api/posts/publish")
    def publish_post(body: PublishPostBody) -> dict:
        account = dashboard.find_account("twitter", body.account_id)
        text = body.text.strip()
        if not text:
            raise HTTPException(400, "Write something first.")

        def work(report) -> dict:
            report("posting", 0.0, "Posting on X with Firefox...")
            _pipeline().publish_tweet(account["id"], text)
            return {}

        return dashboard.submit(Job(
            kind="publish_tweet",
            label=text,
            work=work,
            account_id=account["id"],
            account_name=account["nickname"],
            is_stoppable=False,
        ))


def _add_account_routes(app: FastAPI, dashboard: Dashboard) -> None:
    """
    Adds accounts.

    Args:
        app (FastAPI): The application
        dashboard (Dashboard): The shared state

    Returns:
        None
    """

    @app.get("/api/accounts")
    def list_accounts() -> list[dict]:
        return account_forms.list_accounts()

    @app.get("/api/profiles")
    def list_profiles() -> list[dict]:
        return account_forms.list_profiles()

    @app.post("/api/accounts/{platform}")
    def create_account(platform: Literal["youtube", "twitter"], body: ValuesBody) -> dict:
        if is_hosted() and platform != "youtube":
            raise HTTPException(404, "There are only channels for Shorts here.")
        with dashboard.adding:
            dashboard.check_new_account()
            return account_forms.create_account(platform, body.values)

    @app.patch("/api/accounts/{platform}/{account_id}")
    def edit_account(
        platform: Literal["youtube", "twitter"], account_id: str, body: ValuesBody
    ) -> dict:
        try:
            return account_forms.edit_account(platform, account_id, body.values)
        except KeyError as err:
            raise HTTPException(404, "That account no longer exists.") from err

    @app.delete("/api/accounts/{platform}/{account_id}")
    def delete_account(platform: Literal["youtube", "twitter"], account_id: str) -> dict:
        if any(
            job["account_id"] == account_id and job["finished"] is None
            for job in dashboard.jobs.snapshot()
        ):
            raise HTTPException(409, "This account is being used right now. Wait or cancel the job first.")

        try:
            account_forms.delete_account(platform, account_id)
        except KeyError as err:
            raise HTTPException(404, "That account no longer exists.") from err
        return {}


def _add_schedule_routes(app: FastAPI, dashboard: Dashboard) -> None:
    """
    Adds schedules.

    Args:
        app (FastAPI): The application
        dashboard (Dashboard): The shared state

    Returns:
        None
    """

    def describe_schedule(schedule: dict) -> dict:
        account = get_account(schedule["platform"], schedule["account_id"])
        next_run = schedules.get_next_run(schedule)
        return {
            **schedule,
            "account_name": (account or {}).get("nickname") or "",
            "is_orphan": account is None,
            "next_run": next_run.isoformat() if next_run else None,
        }

    @app.get("/api/schedules")
    def list_schedules() -> list[dict]:
        return [describe_schedule(schedule) for schedule in schedules.list_schedules()]

    @app.post("/api/schedules")
    def add_schedule(body: ScheduleBody) -> dict:
        dashboard.find_account(body.platform, body.account_id)
        return describe_schedule(
            schedules.add_schedule(body.platform, body.account_id, body.times, body.mode)
        )

    @app.patch("/api/schedules/{schedule_id}")
    def edit_schedule(schedule_id: str, body: ScheduleChangeBody) -> dict:
        return describe_schedule(
            schedules.update_schedule(schedule_id, **body.model_dump(exclude_none=True))
        )

    @app.delete("/api/schedules/{schedule_id}")
    def remove_schedule(schedule_id: str) -> dict:
        schedules.remove_schedule(schedule_id)
        return {}

    @app.get("/api/status")
    def get_status() -> dict:
        return {
            # Another terminal or a schedule, the jobs of the dashboard are known already
            "is_other_work_running": dashboard.jobs.running() is None and scheduler.is_work_running(),
            "is_scheduler_open": scheduler.is_runner_open(),
        }


def _add_settings_routes(app: FastAPI, dashboard: Dashboard) -> None:
    """
    Adds the settings.

    Args:
        app (FastAPI): The application
        dashboard (Dashboard): The shared state

    Returns:
        None
    """

    @app.get("/api/settings")
    def get_settings() -> dict:
        return settings.describe()

    @app.patch("/api/settings")
    def edit_settings(body: ValuesBody, request: Request) -> dict:
        with dashboard.access.keeping_session(request.state.session_id):
            settings.save(body.values, is_local=dashboard.access.is_local)
        return settings.describe()

    if get_included_services():
        # The operator chooses the model
        return

    @app.get("/api/models")
    def list_models() -> dict:
        # Loads the client libraries of the providers
        from llm_provider import LLMError, list_models

        try:
            with dashboard.listing_models():
                return {"models": list_models(), "error": ""}
        except LLMError as err:
            return {"models": [], "error": settings.redact(str(err))}

    if is_hosted():
        return

    def describe_chatgpt() -> dict:
        login = dashboard.chatgpt_login
        status = chatgpt.get_status()
        is_selected = False
        with contextlib.suppress(ConfigError):
            is_selected = get_llm_provider() == "chatgpt"
        return {
            **status,
            "is_used": is_selected and status["can_use_plan"],
            "usage_url": chatgpt.USAGE_URL,
            "login": {
                "id": login.id,
                "status": login.status,
                "message": login.message,
                "is_first": login.is_first,
            } if login else None,
        }

    @app.get("/api/chatgpt")
    def get_chatgpt() -> dict:
        return describe_chatgpt()

    @app.post("/api/chatgpt/login")
    def start_chatgpt_login(body: ChatGPTLoginBody) -> dict:
        login = chatgpt.Login(body.account_id or None)
        previous, dashboard.chatgpt_login = dashboard.chatgpt_login, login
        if previous:
            previous.cancel()
        return {**describe_chatgpt(), "url": login.url}

    @app.post("/api/chatgpt/finish")
    def finish_chatgpt_login(body: ChatGPTFinishBody) -> dict:
        if not dashboard.chatgpt_login:
            raise HTTPException(409, "This sign-in is over. Start again.")
        dashboard.chatgpt_login.finish(body.address)
        return describe_chatgpt()

    @app.post("/api/chatgpt/cancel")
    def cancel_chatgpt_login() -> dict:
        if dashboard.chatgpt_login:
            dashboard.chatgpt_login.cancel()
        return describe_chatgpt()

    @app.post("/api/chatgpt/logout")
    def sign_out_of_chatgpt() -> dict:
        return {"is_revoked": chatgpt.sign_out(), **describe_chatgpt()}

    @app.post("/api/settings/check")
    async def check_setup() -> list[dict]:
        return await run_in_threadpool(settings.run_preflight)


def create_app(dashboard: Dashboard) -> FastAPI:
    """
    Builds the web application.

    Args:
        dashboard (Dashboard): The shared state

    Returns:
        app (FastAPI): The application, without the generated API pages of FastAPI
            because they load scripts from a CDN
    """
    app = FastAPI(title="MoneyPrinterV2", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(Guard, access=dashboard.access)
    _add_error_handlers(app)
    _add_session_routes(app, dashboard)
    _add_draft_routes(app, dashboard)
    _add_account_routes(app, dashboard)
    if not is_hosted():
        _add_post_routes(app, dashboard)
        _add_schedule_routes(app, dashboard)
    _add_settings_routes(app, dashboard)
    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")

    return app


class _Server(uvicorn.Server):
    """
    A server that leaves the signals to run_dashboard(), which has jobs to finish.
    """

    @contextlib.contextmanager
    def capture_signals(self):
        """
        Does nothing, instead of handling and raising the signals again.
        """
        yield


def _open_socket(host: str, port: int) -> socket.socket:
    """
    Starts to listen.

    Args:
        host (str): The host name or address
        port (int): The port, 0 for any free one

    Returns:
        listener (socket.socket): The socket

    Raises:
        DashboardError: If the address cannot be used
    """
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    try:
        return socket.create_server((host.strip("[]"), port), family=family)
    except (OSError, OverflowError) as err:
        raise DashboardError(
            f"The dashboard cannot use port {port} on {host}: {err}. "
            "It may already be running in another terminal. If not, choose another port."
        ) from err


def _finish_work(dashboard: Dashboard) -> None:
    """
    Ends the running job and the scheduler before the program exits.

    Args:
        dashboard (Dashboard): The shared state

    Returns:
        None
    """
    try:
        if not dashboard.jobs.close(timeout=0.5):
            job = dashboard.jobs.running()
            if job and job["kind"] in ("publish_draft", "publish_tweet"):
                info(" => Waiting until publishing is finished (Ctrl+C to stop it)...")
                while not dashboard.jobs.close(timeout=0.5):
                    pass
            elif job:
                info(" => Stopping the current job...")
                if not dashboard.jobs.close(timeout=STOP_TIMEOUT_SECONDS):
                    warning("The current job did not stop in time. It ends with the dashboard.")
        scheduler.shutdown()
    except KeyboardInterrupt:
        warning("Stopped without waiting.")
    finally:
        scheduler.abort()


def run_dashboard(host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True) -> None:
    """
    Runs the dashboard until Ctrl+C.

    Args:
        host (str): The address to listen on. Others can only reach the dashboard if
            this is not a local one, and then dashboard_password must be set.
        port (int): The port to listen on
        open_browser (bool): Whether to open the page in the default browser

    Returns:
        None

    Raises:
        DashboardError: If the dashboard cannot be started
    """
    if not is_local_host(host) and len(settings.get_password()) < MIN_PASSWORD_LENGTH:
        raise DashboardError(
            f"With --host {host}, everybody in your network could publish with your accounts. "
            f"Set dashboard_password in config.json to at least {MIN_PASSWORD_LENGTH} characters first."
        )

    dashboard = Dashboard(host)
    listener = _open_socket(host, port)
    port = listener.getsockname()[1]
    server = _Server(uvicorn.Config(
        create_app(dashboard),
        host=host,
        port=port,
        log_level="warning",
        access_log=False,
        server_header=False,
        timeout_graceful_shutdown=2,
    ))
    dashboard.is_stopping = lambda: server.should_exit

    shown_host = "127.0.0.1" if host in ("0.0.0.0", "::", "[::]", "localhost") else host.strip("[]")
    url = f"http://{f'[{shown_host}]' if ':' in shown_host else shown_host}:{port}"

    def stop(number, _) -> None:
        server.should_exit = True

    previous_handlers = {}
    if threading.current_thread() is threading.main_thread():
        for name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGBREAK"):
            if hasattr(signal, name):
                number = getattr(signal, name)
                previous_handlers[number] = signal.signal(number, stop)

    scheduler.recover_drafts()
    scheduler.start()
    success(f"The dashboard is running at {url}")
    info("Keep this window open. Press Ctrl+C to stop.", False)
    if not is_local_host(host):
        warning(
            "Other devices in your network can reach it too. The connection is not encrypted, "
            "so only do this in a network you trust."
        )

    # Not shown until much later otherwise if the output goes to a file
    sys.stdout.flush()

    if open_browser:
        # The socket already listens, so the page loads even if the server needs a moment
        threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()

    try:
        server.run(sockets=[listener])
    finally:
        for number, handler in previous_handlers.items():
            signal.signal(number, handler)
        listener.close()
        _finish_work(dashboard)
