"""The images of all scenes: several at once, and what happens if some fail."""

import json
import os
import sys
import threading
import time

import pytest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")

if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import config
from classes import YouTube as module
from classes.YouTube import YouTube
from image_provider import ImageError
from storyboard import StoryScene, VideoGenerationError


@pytest.fixture
def youtube(tmp_path, monkeypatch):
    for target in (config, module):
        monkeypatch.setattr(target, "ROOT_DIR", str(tmp_path))
    (tmp_path / "config.json").write_text(json.dumps({"verbose": False}))
    youtube = YouTube("yt-1", "nick", "/no/profile", "space", "English")
    youtube.scenes = [StoryScene(f"Sentence {i}.", str(i)) for i in range(8)]
    youtube.progress = []
    youtube._on_progress = lambda *progress: youtube.progress.append(progress)
    return youtube


@pytest.fixture
def provider(monkeypatch):
    """An image provider that fails for some prompts and writes the prompt into the file."""

    class Provider:
        errors = {}
        seconds = 0.0
        prompts = []
        most_at_once = 0

    provider = Provider()
    provider.errors, provider.prompts = {}, []
    lock, running = threading.Lock(), set()

    def generate_image(prompt, output_path):
        with lock:
            provider.prompts.append(prompt)
            running.add(prompt)
            provider.most_at_once = max(provider.most_at_once, len(running))
        time.sleep(provider.seconds)
        with lock:
            running.discard(prompt)
        if prompt in provider.errors:
            raise provider.errors[prompt]
        with open(output_path, "w", encoding="utf-8") as file:
            file.write(prompt)
        return output_path

    monkeypatch.setattr(module, "generate_image", generate_image)
    return provider


def _shown(youtube):
    return [open(path, encoding="utf-8").read() for path in youtube.images]


def test_three_images_at_once_in_the_right_order(youtube, provider):
    provider.seconds = 0.05
    images = youtube.generate_images()

    assert provider.most_at_once == 3
    assert _shown(youtube) == [str(i) for i in range(8)]
    assert len(set(images)) == 8
    assert [fraction for _, fraction, _ in youtube.progress] == [i / 8 for i in range(1, 9)]
    assert youtube.progress[-1][2] == "8 of 8 images"


def test_failed_images_are_covered_by_their_neighbours(youtube, provider, capsys):
    provider.errors = {"0": ImageError("blocked"), "4": ImageError("blocked")}
    youtube.generate_images()
    assert _shown(youtube) == ["1", "1", "2", "3", "3", "5", "6", "7"]
    assert "Continuing with 6 of 8 images" in capsys.readouterr().out


def test_permanent_error_stops_all_requests(youtube, provider):
    provider.seconds = 0.2
    provider.errors = {"0": ImageError("Quota exceeded", is_permanent=True)}
    youtube.generate_images()
    # Only what was already requested
    assert len(provider.prompts) <= 5
    assert len(youtube.images) == 8


def test_no_images_is_a_clear_error(youtube, provider):
    provider.seconds = 0.05
    provider.errors = {str(i): ImageError("blocked by the filter") for i in range(8)}
    with pytest.raises(VideoGenerationError, match="No images could be generated: blocked by"):
        youtube.generate_images()
    # Gives up after several failures in a row
    assert len(provider.prompts) < 8

    youtube.scenes = []
    with pytest.raises(VideoGenerationError, match="no image prompts"):
        youtube.generate_images()


def test_unexpected_errors_are_not_hidden(youtube, provider):
    provider.errors = {"1": TypeError("a bug")}
    with pytest.raises(TypeError, match="a bug"):
        youtube.generate_images()


def test_photographers_are_credited(youtube, provider, monkeypatch):
    youtube.metadata = {"title": "T", "description": "Text"}
    credits = {"1": "Photo by A", "2": "Photo by B", "3": "Photo by A"}
    monkeypatch.setattr(
        module, "get_image_credit", lambda path: credits.get(open(path, encoding="utf-8").read())
    )
    youtube.generate_images()
    assert youtube.metadata["description"] == "Text\nPhoto by A\nPhoto by B"
