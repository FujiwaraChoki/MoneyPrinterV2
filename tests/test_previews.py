"""A Short before it is a video, and the video that is made of it."""
import os
import time

import av
import numpy as np
import pytest
import soundfile as sf

from PIL import Image

from automation_project import add_youtube_account, use_fake_youtube, use_folder
from test_storyboard import llm, writer  # noqa: F401

import pipeline
import previews
import storyboard

from classes import YouTube as module
from classes.YouTube import YouTube
from llm_provider import LLMError
from storyboard import StoryScene, StoryWriter, VideoGenerationError

WORDS = [(0.0, 0.5, "Don't"), (0.5, 1.0, "stop."), (1.0, 1.5, "Cats"), (1.5, 2.0, "sleep.")]


@pytest.fixture
def project(tmp_path, monkeypatch):
    use_folder(monkeypatch, tmp_path)
    add_youtube_account(tmp_path)
    monkeypatch.setattr(pipeline, "fetch_songs", lambda: None)
    monkeypatch.setattr(YouTube, "_check_providers", lambda self: None)
    return tmp_path


@pytest.fixture
def services(project, monkeypatch):
    """What the services would return. The steps after them are real."""
    calls = []

    def write_storyboard(self, *args, **options):
        calls.append("script")
        return [StoryScene("Don't stop.", "a red sign"), StoryScene("Cats sleep.", "a blue cat")]

    def write_metadata(self, *args, **options):
        calls.append("metadata")
        return {"title": "Sleepy cats", "description": "Cats.", "tags": []}

    def generate_image(prompt, path):
        calls.append(prompt)
        # The first one is there before the second one
        time.sleep(0.3 if "blue" in prompt else 0)
        Image.new("RGB", (90, 160), prompt.split()[1]).save(path)
        return path

    def synthesize(self, text, path):
        calls.append("voice")
        if services_state.get("is_mute"):
            raise RuntimeError("No voice today")
        times = np.arange(2 * 24000) / 24000
        sf.write(path, np.where(times < 1, 0.1, 0.8) * np.sin(times * 2000), 24000)
        return path

    services_state = {"calls": calls}
    monkeypatch.setattr(StoryWriter, "write_storyboard", write_storyboard)
    monkeypatch.setattr(StoryWriter, "write_metadata", write_metadata)
    monkeypatch.setattr(module, "generate_image", generate_image)
    monkeypatch.setattr(module, "get_image_credit", lambda path: "Photo by Ann on Pexels: https://pexels.com/1")
    monkeypatch.setattr(pipeline, "_get_tts", lambda language: type("Voice", (), {
        "synthesize": synthesize, "last_words": WORDS})())
    return services_state


def make(on_progress=None):
    return pipeline.create_preview("yt-1", "  Why  cats sleep ", on_progress)


def test_a_preview_grows_while_it_is_made(services):
    seen = []

    def look(stage, fraction, message):
        preview = previews.load_preview()
        seen.append((stage, preview and sum(bool(scene["image"]) for scene in preview["scenes"]), preview and preview["is_ready"]))

    preview = make(look)
    assert seen[0] == ("script", None, None)
    assert ("images", 1, False) in seen and ("voice", 2, False) in seen
    assert preview["is_ready"] and preview["topic"] == "Why cats sleep"
    assert [scene["narration"] for scene in preview["scenes"]] == ["Don't stop.", "Cats sleep."]
    assert preview["credits"] == ["Photo by Ann on Pexels: https://pexels.com/1"]
    assert [word[2] for word in preview["words"]] == ["Don't", "stop.", "Cats", "sleep."]
    for scene, color in zip(preview["scenes"], [(254, 0, 0), (0, 0, 254)], strict=True):
        with Image.open(previews.find_file(scene["image"])) as image:
            assert image.format == "JPEG" and np.abs(np.subtract(image.getpixel((40, 40)), color)).max() < 4
    assert sf.info(previews.find_file(preview["voice"])).duration == pytest.approx(2, abs=0.2)
    quiet, loud = preview["loudness"][3], preview["loudness"][-4]
    assert quiet < 30 and loud > 90


def test_the_video_is_made_of_the_preview(services, project):
    make()
    services["calls"].clear()
    draft = pipeline.create_short("yt-1", topic="Why cats sleep")
    # Nothing that they have seen is made again
    assert services["calls"] == ["metadata"]
    assert draft["title"] == "Sleepy cats" and draft["description"].count("Photo by Ann") == 1
    assert previews.load_preview() is None
    with av.open(os.path.join(project, "output", draft["id"], "video.mp4")) as container:
        first = next(container.decode(video=0)).to_ndarray(format="rgb24")
        assert np.argmax(first[40, 40]) == 0
        assert container.duration / 1e6 > 1.5


def test_a_preview_without_a_voice_can_be_read(services):
    services["is_mute"] = True
    preview = make()
    assert preview["is_ready"] and preview["voice"] == "" and preview["loudness"] == []
    assert len(preview["words"]) == 4 and preview["scenes"][-1]["end"] > 1
    # The video needs one
    services["is_mute"] = False
    services["calls"].clear()
    pipeline.create_short("yt-1", topic="Why cats sleep")
    assert services["calls"] == ["metadata", "voice"]


def test_only_the_same_topic_and_channel_use_it(services):
    preview = make()
    assert previews.find_preview("yt-1", "Why cats sleep\n") == preview
    assert previews.find_preview("yt-2", "Why cats sleep") is None
    assert previews.find_preview("yt-1", "Why dogs sleep") is None and previews.find_preview("yt-1", None) is None
    os.remove(previews.find_file(preview["scenes"][1]["image"]))
    assert previews.find_preview("yt-1", "Why cats sleep") is None


def test_a_new_preview_replaces_the_old_one(services, project):
    old = make()
    new = make()
    assert old["id"] != new["id"]
    assert {name.split("-")[0] for name in os.listdir(project / "preview")} == {"preview.json", new["id"]}
    previews.delete_preview(older_than=100)
    assert previews.load_preview()
    previews.delete_preview()
    previews.delete_preview()
    assert previews.load_preview() is None


@pytest.mark.parametrize("name", ["preview.json", "../config.json", "0123abcd-1.png", "0123abcd-1.jpg/..", ""])
def test_only_files_of_the_preview_are_found(services, project, name):
    make()
    assert previews.find_file(name) is None


@pytest.mark.parametrize("content", ["", "[]", "{}", '{"scenes": []}'])
def test_a_broken_preview_counts_as_none(project, content):
    (project / "preview").mkdir()
    (project / "preview" / "preview.json").write_text(content)
    assert previews.load_preview() is None


def test_a_failed_short_keeps_the_preview(services, project, monkeypatch):
    make()
    fake = use_fake_youtube(monkeypatch)
    fake.generate_error = RuntimeError("broken")
    with pytest.raises(pipeline.PipelineError):
        pipeline.create_short("yt-1", topic="Why cats sleep")
    assert fake.instances[0].preview == previews.load_preview() is not None


def test_a_name_and_topics_for_a_new_channel(writer, llm):  # noqa: F811
    ideas = [{"evidence": "Known", "topic": topic} for topic in ('"The Bloop came from ice."', "The Bloop came from ice", "Laika", "Voyager")]
    llm.json_replies = [{"name": "Odd Orbit", "ideas": ideas}]
    assert writer.write_start(2) == {"name": "Odd Orbit", "topics": ["The Bloop came from ice", "Laika"]}
    assert "English" in llm.json_prompts[0] and "space" in llm.systems[0]


@pytest.mark.parametrize("reply", [{"name": "Odd Orbit", "ideas": []}, LLMError("offline")])
def test_no_topics_for_a_new_channel(writer, llm, reply):  # noqa: F811
    llm.json_replies = [reply]
    with pytest.raises(VideoGenerationError):
        writer.write_start(3)
    assert storyboard.MAX_NAME_LENGTH < 100
