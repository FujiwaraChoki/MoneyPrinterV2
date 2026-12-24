"""The YouTube class around the other modules: steps, progress, script and the cache."""

import json
import os
import sys

import pytest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")

if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import cache
import config
import drafts
import storyboard
import youtube_studio
from classes import YouTube as module
from classes.YouTube import YouTube
from llm_provider import LLMError
from storyboard import StoryScene, VideoGenerationError


@pytest.fixture
def root(tmp_path, monkeypatch):
    """A project folder of its own, with a config and an empty cache."""
    for target in (config, cache, drafts, module):
        monkeypatch.setattr(target, "ROOT_DIR", str(tmp_path))
    (tmp_path / "config.json").write_text(json.dumps({"nanobanana2_api_key": "key"}))
    return tmp_path


@pytest.fixture
def youtube(root):
    return YouTube("yt-1", "nick", "/no/profile", "space", "English")


@pytest.fixture
def broken_llm(monkeypatch):
    """Fails like a server that is not running. Returns the prompts."""
    prompts = []

    def fail(prompt, *args, **kwargs):
        prompts.append(prompt)
        raise LLMError("Could not connect to Ollama")

    monkeypatch.setattr(storyboard, "generate_json", fail)
    monkeypatch.setattr(storyboard, "generate_text", fail)
    return prompts


def test_no_browser_until_it_is_needed(youtube, monkeypatch):
    # Issue 221: a blank Firefox window was open while the LLM was working
    started, closed = [], []
    monkeypatch.setattr(
        youtube_studio, "create_firefox", lambda path: started.append(path) or "firefox"
    )
    monkeypatch.setattr(youtube_studio, "quit_browser", closed.append)

    youtube.quit()
    assert started == []

    assert youtube.browser == youtube.browser == "firefox"
    assert started == ["/no/profile"]

    youtube.quit()
    youtube.quit()
    assert closed == [None, "firefox", None]


def test_persona_reaches_the_writer(root, broken_llm):
    youtube = YouTube("yt-1", "nick", "/no/profile", "space", "German", persona="a grumpy pirate")
    with pytest.raises(LLMError):
        youtube.generate_topic()
    assert youtube.persona == "a grumpy pirate"
    assert "a grumpy pirate" in broken_llm[-1]

    # Records without a persona
    assert YouTube("yt-1", "nick", "/no/profile", "space", "German", persona=None).persona == ""


def test_cleaned_script_reaches_the_tts(youtube):
    spoken = []

    class FakeTts:
        last_words = None

        def synthesize(self, text, path):
            spoken.append(text)
            return path

    youtube.script = "Don't stop, *it's* fine."
    path = youtube.generate_script_to_speech(FakeTts())

    assert spoken == ["Don't stop, it's fine."]
    assert os.path.dirname(path) == os.path.join(module.ROOT_DIR, ".mp")


def test_script_and_prompts_come_from_the_scenes(youtube, monkeypatch):
    scenes = [StoryScene("One fact.", "a cat"), StoryScene("Another.", "a dog")]
    asked = []
    youtube._writer.write_storyboard = lambda *args: asked.append(args) or scenes
    youtube._writer.illustrate = lambda topic, script: [StoryScene(script, topic)]
    youtube.subject = "cats"

    assert youtube.generate_script() == "One fact. Another."
    assert asked == [("cats", 4)]
    assert youtube.generate_prompts() == ["a cat", "a dog"]

    # A script from somewhere else needs its own images
    youtube.script = "My *own* script."
    assert youtube.generate_prompts() == ["cats"]
    assert youtube.script == "My own script."


def test_recent_titles_come_from_videos_and_drafts(root, youtube):
    cache.add_account("youtube", {"id": "yt-1", "videos": [{"title": "Uploaded"}, {"url": "no title"}]})
    for number, (account, title) in enumerate((("yt-1", "First"), ("yt-2", "Other"), ("yt-1", "Second"))):
        draft_id = f"20260101-00000{number}-abcdef"
        folder = root / "output" / draft_id
        folder.mkdir(parents=True)
        draft = {"id": draft_id, "account_id": account, "title": title, "topic": f"{title} topic"}
        (folder / "draft.json").write_text(json.dumps({"status": "draft", "created": "", **draft}))

    assert youtube._get_recent_titles() == [
        "Uploaded", "First", "First topic", "Second", "Second topic",
    ]


@pytest.mark.parametrize("values", [{}, {"nanobanana2_api_key": "key", "tts_provider": "openai"}])
def test_missing_settings_are_reported_before_any_work(root, monkeypatch, youtube, broken_llm, values):
    (root / "config.json").write_text(json.dumps(values))
    for name in ("GEMINI_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)

    with pytest.raises(VideoGenerationError, match="_(key|model) is not configured"):
        youtube.generate_video(None)
    assert broken_llm == []


def test_llm_failure_is_reported(youtube, broken_llm):
    with pytest.raises(VideoGenerationError, match="topic failed: Could not connect to Ollama"):
        youtube.generate_video(None)


def test_second_video_starts_empty(youtube, broken_llm):
    # The images of the first video stayed in the list, but their files were removed
    youtube.scenes = [StoryScene("Text.", "prompt", "/gone.png")]
    youtube.video_path = "/gone.mp4"
    assert youtube.images == ["/gone.png"]
    with pytest.raises(VideoGenerationError):
        youtube.generate_video(None)
    assert youtube.images == []
    assert youtube.video_path is None


def test_progress_of_every_stage(root, monkeypatch):
    progress = []
    youtube = YouTube(
        "yt-1", "nick", "/no/profile", "space", "English",
        on_progress=lambda *args: progress.append(args),
    )
    for name in (
        "generate_topic", "generate_script", "generate_metadata", "generate_prompts",
        "generate_images", "generate_script_to_speech", "generate_captions",
    ):
        monkeypatch.setattr(youtube, name, lambda *args: "")
    monkeypatch.setattr(youtube, "combine", lambda: "video.mp4")

    youtube.generate_video(None)

    stages = list(dict.fromkeys(stage for stage, _, _ in progress))
    assert stages == ["topic", "script", "images", "voice", "captions", "render"]
    for stage in stages:
        fractions = [fraction for name, fraction, _ in progress if name == stage]
        assert fractions == sorted(fractions)
        assert (fractions[0], fractions[-1]) == (0.0, 1.0)
    assert all(message for _, _, message in progress)


def test_videos_are_stored_per_account(root, youtube):
    # The old version wrote {"videos": []}, which nothing else could read
    assert youtube.get_videos() == []

    for account_id in ("yt-0", "yt-1"):
        cache.add_account("youtube", {"id": account_id, "nickname": account_id})
    youtube.add_video({"title": "one \U0001F600"})
    youtube.add_video({"title": "two"})

    assert [video["title"] for video in youtube.get_videos()] == ["one \U0001F600", "two"]
    assert "videos" not in cache.get_account("youtube", "yt-0")
