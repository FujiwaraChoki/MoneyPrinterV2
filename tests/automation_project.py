"""A temporary project folder and stand-ins for the slow parts, used by several tests."""
import json
import os
import sys

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")

if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import cache
import config
import drafts
import llm_provider
import scheduler
import utils


def use_folder(monkeypatch, folder, **settings):
    """Makes the app use another folder than the project itself."""
    for module in (config, scheduler):
        monkeypatch.setattr(module, "ROOT_DIR", str(folder))
    monkeypatch.setattr(llm_provider, "_selected_model", None)
    # Never the Ollama of the developer
    monkeypatch.setattr(llm_provider, "_list_ollama_models", lambda: ["one:1b", "two:1b"])
    monkeypatch.setattr(scheduler, "_file_locks", {})
    (folder / ".mp").mkdir(exist_ok=True)
    (folder / "profile").mkdir(exist_ok=True)
    (folder / "config.json").write_text(json.dumps({
        "verbose": False, "ollama_model": "configured-model",
        "firefox_profile": str(folder / "profile"), **settings,
    }))
    return folder


def add_youtube_account(folder, account_id="yt-1", **extra):
    cache.add_account("youtube", {
        "id": account_id,
        "nickname": f"Channel {account_id}",
        "firefox_profile": str(folder / "profile"),
        "niche": "finance",
        "language": "English",
        "videos": [],
        **extra,
    })


def add_twitter_account(folder, account_id="tw-1", **extra):
    cache.add_account("twitter", {
        "id": account_id,
        "nickname": f"Bot {account_id}",
        "firefox_profile": str(folder / "profile"),
        "topic": "finance",
        "posts": [],
        **extra,
    })


class FakeYouTube:
    """Follows the interface of classes.YouTube, but writes a tiny file and opens no browser."""

    title = "Why ETFs? #money"
    # What the next upload does: True, False or an exception
    upload_result = True
    generate_error = None
    instances = []

    def __init__(
        self, account_uuid, account_nickname, fp_profile_path, niche, language,
        channel_id=None, persona="", on_progress=None,
    ):
        self._account_uuid = account_uuid
        self._account_nickname = account_nickname
        self.settings = (fp_profile_path, niche, language, channel_id, persona)
        self.on_progress = on_progress
        self.subject = self.script = ""
        self.metadata = {}
        self.video_path = None
        self.uploaded_video_url = None
        self.visibility = "not uploaded"
        self.quits = 0
        type(self).instances.append(self)

    def generate_video(self, tts, topic=None, preview=None):
        self.preview = preview
        self.tts = tts
        if self.on_progress:
            self.on_progress("topic", 0.0, "Finding a topic")
        if self.generate_error:
            raise self.generate_error
        self.subject = topic or "ETFs"
        self.script = "Buy the whole market."
        self.metadata = {"title": self.title, "description": "About ETFs", "tags": ["etf", "money"]}
        path = os.path.join(cache.get_cache_path(), f"{utils.get_temp_file_prefix()}video.mp4")
        with open(path, "wb") as file:
            file.write(b"video")
        self.video_path = path
        return path

    def upload_video(self, visibility=None):
        self.visibility = visibility
        self.uploaded = (dict(self.metadata), self.video_path, os.path.isfile(self.video_path))
        self.draft_status = drafts.get_draft(os.path.basename(os.path.dirname(self.video_path)))["status"]
        if isinstance(self.upload_result, BaseException):
            raise self.upload_result
        if self.upload_result:
            self.uploaded_video_url = "https://www.youtube.com/watch?v=abc"
        return self.upload_result

    def quit(self):
        self.quits += 1


def use_fake_youtube(monkeypatch):
    """Replaces the video automation of the pipeline. Returns the class, to change its results."""
    import pipeline

    fake = type("FakeYouTube", (FakeYouTube,), {"instances": []})
    monkeypatch.setattr(pipeline, "YouTube", fake)
    monkeypatch.setattr(pipeline, "TTS", lambda language: f"tts-{language}")
    monkeypatch.setattr(pipeline, "_tts", {})
    return fake


class FakeTwitter:
    """Follows the interface of classes.Twitter without a browser and a language model."""

    text = "A post about finance"
    error = None
    posted = []
    instances = []

    def __init__(self, account_uuid, account_nickname, fp_profile_path, topic, persona=""):
        self.settings = (account_uuid, account_nickname, fp_profile_path, topic, persona)
        self.quits = 0
        type(self).instances.append(self)

    def generate_post(self):
        return self.text

    def post(self, text=None):
        if self.error:
            raise self.error
        self.posted.append(text)

    def quit(self):
        self.quits += 1


def use_fake_twitter(monkeypatch):
    """Replaces the Twitter bot of the pipeline. Returns the class, to change its results."""
    import pipeline

    fake = type("FakeTwitter", (FakeTwitter,), {"instances": [], "posted": []})
    monkeypatch.setattr(pipeline, "Twitter", fake)
    return fake
