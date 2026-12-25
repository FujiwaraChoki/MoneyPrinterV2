"""The first minutes of a new user: ideas for a channel, and a preview of the first Short."""

from typing import TYPE_CHECKING

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

import previews

from cache import get_account, get_accounts
from config import get_included_services
from hosted.render import run_worker
from web import account_forms, settings
from web.jobs import ACTIVE_STATUSES, Job

if TYPE_CHECKING:
    from hosted.workspace import HostedDashboard

HOUR = 3600
IDEAS_PER_HOUR = 12
# Of all users together, for every preview they can make in this time
IDEAS_PER_PREVIEW = 6
KINDS = ("start", "preview")


class StartBody(BaseModel):
    subject: str = Field(min_length=1, max_length=500)
    language: str = Field(min_length=1, max_length=60)
    persona: str = Field(default="", max_length=2000)


class PreviewBody(StartBody):
    name: str = Field(min_length=1, max_length=60)
    topic: str = Field(min_length=1, max_length=200)
    # The channel of an earlier preview, which is changed then
    account_id: str = Field(default="", max_length=100)


def _count_previews_left(dashboard: "HostedDashboard") -> int:
    """
    Counts the previews a user can still make today.

    Args:
        dashboard (HostedDashboard): The dashboard of the user

    Returns:
        count (int): 0 as well if all users together have used them up
    """
    limits, store = dashboard.server.limits, dashboard.server.store
    if store.get_total("preview") >= limits.total_previews_per_day:
        return 0
    return max(0, limits.previews_per_day - store.get_count(dashboard.user_id, "preview"))


def _save_channel(dashboard: "HostedDashboard", body: PreviewBody) -> dict:
    """
    Stores what the user said about the channel.

    Args:
        dashboard (HostedDashboard): The dashboard of the user
        body (PreviewBody): The answers

    Returns:
        account (dict): The channel as shown on the page
    """
    values = {"nickname": body.name, "subject": body.subject, "language": body.language, "persona": body.persona}
    if body.account_id and get_account("youtube", body.account_id):
        return account_forms.edit_account("youtube", body.account_id, values)
    dashboard.check_new_account()
    if not get_accounts("youtube"):
        # The voice the page has played, and the only one that speaks every language
        settings.save({"tts_provider": "edge"})
    return account_forms.create_account("youtube", values)


def add_start_routes(app: FastAPI, dashboard: "HostedDashboard") -> None:
    """
    Adds the routes for the page at /start. They need the services of the operator,
    because nobody has keys in the first minute.

    Args:
        app (FastAPI): The application of the dashboard
        dashboard (HostedDashboard): The dashboard

    Returns:
        None
    """
    server, user_id = dashboard.server, dashboard.user_id
    limits, store, rates = server.limits, server.store, server.rates

    def check() -> None:
        if not get_included_services():
            raise HTTPException(404, "This server does not offer previews.")
        if any(job["kind"] in KINDS and job["status"] in ACTIVE_STATUSES for job in dashboard.jobs.snapshot()):
            raise HTTPException(409, "The press is still busy with the last one.")
        if server.prepares.waiting >= limits.total_waiting:
            raise HTTPException(503, "The queue is full right now. Please try again a little later.")

    def work(task: dict, stage: str, report) -> dict:
        def on_wait(ahead: int) -> None:
            report(stage, 0.0, "Waiting for the press")

        with server.prepares.take(on_wait):
            return run_worker(dashboard.folder, {**task, "cores": 1}, report, limits.prepare_minutes)

    @app.get("/api/start")
    def get_start() -> dict:
        preview = previews.load_preview()
        account = get_account("youtube", preview["account_id"]) if preview else None
        return {
            # Without the channel, nothing can be made of it anymore
            "preview": preview if account else None,
            "account": account_forms.describe_account("youtube", account) if account else None,
            "previews_left": _count_previews_left(dashboard) if get_included_services() else 0,
        }

    @app.get("/api/start/files/{name}")
    def send_file(name: str) -> FileResponse:
        path = previews.find_file(name)
        if path is None:
            raise HTTPException(404, "This file no longer exists.")
        # Another preview has other names
        return FileResponse(path, headers={"Cache-Control": "private, max-age=86400, immutable"})

    @app.post("/api/start/ideas")
    def find_ideas(body: StartBody) -> dict:
        with dashboard.adding:
            check()
            if not rates.allow(f"ideas {user_id}", IDEAS_PER_HOUR, HOUR):
                raise HTTPException(429, "Those were a lot of ideas. Type your own topic, or come back in an hour.")
            if not rates.allow("ideas", limits.total_previews_per_hour * IDEAS_PER_PREVIEW, HOUR):
                raise HTTPException(503, "Many people are at the press right now. Type your own topic.")
            return dashboard.submit(Job(
                kind="start", label=body.subject,
                work=lambda report: work({"kind": "start", **body.model_dump()}, "ideas", report),
            ))

    @app.post("/api/start/preview")
    def make_preview(body: PreviewBody) -> dict:
        def make(report) -> dict:
            try:
                return work({"kind": "preview", "account_id": account["id"], "topic": topic}, "script", report)
            except Exception:
                store.count(user_id, "preview", -1)
                raise

        topic = " ".join(body.topic.split())
        with dashboard.adding:
            check()
            if not topic:
                raise HTTPException(400, "Type a topic first.")
            account = _save_channel(dashboard, body)
            # Failed ones are given back, but not for ever
            if not rates.allow(f"previews {user_id}", limits.previews_per_day * 3, HOUR):
                raise HTTPException(429, "Too many tries. Try again in an hour.")
            if store.get_count(user_id, "preview") >= limits.previews_per_day:
                raise HTTPException(429, f"You have seen the {limits.previews_per_day} free previews of today.")
            if not rates.allow("previews", limits.total_previews_per_hour, HOUR):
                raise HTTPException(503, "Many people are at the press right now, so there are no free previews for a while.")
            if not store.reserve(user_id, "preview", limits.previews_per_day, limits.total_previews_per_day):
                raise HTTPException(503, "The free previews of today are gone. There are new ones tomorrow.")
            return dashboard.submit(Job(
                kind="preview", label=topic, work=make, account_id=account["id"], account_name=account["nickname"],
            ))
