"""Contains no tests, but the dashboard on a temporary project folder for the other test_web files."""
import contextlib
import threading
import time

from fastapi.testclient import TestClient

from automation_project import add_twitter_account, add_youtube_account, use_folder

import drafts
import uvicorn
import web.server

from web.server import Dashboard, create_app

ORIGIN = "http://127.0.0.1:8765"


def use_project(monkeypatch, folder, **settings):
    """A project with one account per platform."""
    use_folder(monkeypatch, folder, **settings)
    monkeypatch.setenv("HOME", str(folder))
    monkeypatch.setenv("USERPROFILE", str(folder))
    for name in ("XDG_CONFIG_HOME", "APPDATA"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(drafts, "_create_thumbnail", write_thumbnail)
    add_youtube_account(folder)
    add_twitter_account(folder)
    return folder


def write_thumbnail(_, path):
    with open(path, "wb") as file:
        file.write(b"\xff\xd8 not really a picture")


def make_draft(folder, content=b"0123456789" * 100, **fields):
    """A finished draft, as the pipeline leaves it behind."""
    video = folder / "finished.mp4"
    video.write_bytes(content)

    class Finished:
        video_path = str(video)
        metadata = {"title": "Why cats sleep", "description": "About cats", "tags": ["cats"]}
        subject, script = "Cats", "Cats sleep a lot."
        _account_uuid, _account_nickname = "yt-1", "Channel yt-1"

    draft = drafts.create_draft(Finished())
    return drafts.update_draft(draft["id"], **fields) if fields else draft


class Browser:
    """Sends requests like the page does: with the token and from the same origin."""

    def __init__(self, dashboard=None, base_url=ORIGIN):
        self.dashboard = dashboard or Dashboard()
        self.client = TestClient(
            create_app(self.dashboard), base_url=base_url, raise_server_exceptions=False
        )
        self.headers = {"Origin": base_url, "X-MPV2-Token": self.dashboard.access.token}

    def get(self, path, **options):
        return self.client.get(path, **options)

    def send(self, method, path, body=None, **headers):
        return self.client.request(
            method, path, json=body or {}, headers={**self.headers, **headers}
        )

    def wait(self, job, *statuses):
        """Waits until a job ended, or has one of some statuses."""
        for _ in range(500):
            current = next(
                entry for entry in self.dashboard.jobs.snapshot() if entry["id"] == job["id"]
            )
            if current["status"] in statuses or (not statuses and current["finished"]):
                return current
            time.sleep(0.01)
        raise AssertionError(f"The job is still {current['status']}")


@contextlib.contextmanager
def running_server(dashboard):
    """Serves a dashboard on a free port, for real connections."""
    listener = web.server._open_socket("127.0.0.1", 0)
    server = web.server._Server(uvicorn.Config(
        create_app(dashboard), log_level="warning", timeout_graceful_shutdown=1
    ))
    dashboard.is_stopping = lambda: server.should_exit
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{listener.getsockname()[1]}"
    finally:
        server.should_exit = True
        thread.join(5)
        listener.close()
        assert not thread.is_alive(), "The server did not stop"
