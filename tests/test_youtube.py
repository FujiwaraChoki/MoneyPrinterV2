"""Everything around text: topic, script, metadata, image prompts and the cache."""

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
from classes import YouTube as module
from classes.YouTube import VideoGenerationError, YouTube
from llm_provider import EmptyReplyError, LLMError


@pytest.fixture
def root(tmp_path, monkeypatch):
    """A project folder of its own, with a config and an empty cache."""
    for target in (config, cache, module):
        monkeypatch.setattr(target, "ROOT_DIR", str(tmp_path))
    (tmp_path / "config.json").write_text(json.dumps({"nanobanana2_api_key": "key"}))
    return tmp_path


@pytest.fixture
def youtube(root):
    return YouTube("yt-1", "nick", "/no/profile", "space", "English")


def answer(monkeypatch, *replies):
    """Lets the LLM give these replies, the last one forever. Returns the prompts."""
    prompts = []

    def generate_text(prompt, model_name=None):
        reply = replies[min(len(prompts), len(replies) - 1)]
        prompts.append(prompt)
        assert len(prompts) < 50, "endless loop"
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(module, "generate_text", generate_text)
    return prompts


# Browser


def test_no_browser_until_it_is_needed(youtube, monkeypatch):
    # Issue 221: a blank Firefox window was open while the LLM was working
    started, closed = [], []
    monkeypatch.setattr(module, "create_firefox", lambda path: started.append(path) or "firefox")
    monkeypatch.setattr(module, "quit_browser", closed.append)

    youtube.quit()
    assert started == []

    assert youtube.browser == youtube.browser == "firefox"
    assert started == ["/no/profile"]

    youtube.quit()
    youtube.quit()
    assert closed == [None, "firefox", None]


# Script


@pytest.mark.parametrize(
    "raw, cleaned",
    [
        # Without the apostrophes "she'll" is spoken as "shell"
        ("Don't stop, she'll win: it's 50% off!", "Don't stop, she'll win: it's 50% off!"),
        ("**Bold** #claim\n\n`code` _here_", "Bold claim code here"),
        ("Wow \U0001F600\U0001F44D\U0001F3FD so ❤️ good \U0001F468‍\U0001F469‍\U0001F467!", "Wow so good !"),
        ('"The whole script. In quotes."', "The whole script. In quotes."),
        ('"One," he said. "Two."', '"One," he said. "Two."'),
        ("日本の桜は、春の象徴です。毎年！", "日本の桜は、春の象徴です。毎年！"),
        ("नमस्ते दुनिया। क्षेत्र", "नमस्ते दुनिया। क्षेत्र"),
        ("Größe à 25°C – l’été €5", "Größe à 25°C – l’été €5"),
    ],
)
def test_clean_script(youtube, raw, cleaned):
    assert youtube._clean_script(raw) == cleaned


def test_cleaned_script_reaches_the_tts(youtube):
    spoken = []

    class FakeTts:
        def synthesize(self, text, path):
            spoken.append(text)

    youtube.script = "Don't stop, *it's* fine."
    path = youtube.generate_script_to_speech(FakeTts())

    assert spoken == ["Don't stop, it's fine."]
    assert os.path.dirname(path) == os.path.join(module.ROOT_DIR, ".mp")


def test_too_long_script_is_shortened_after_a_few_attempts(youtube, monkeypatch):
    prompts = answer(monkeypatch, "This is a sentence. " * 400)

    script = youtube.generate_script()

    assert len(prompts) == module.MAX_LLM_ATTEMPTS
    assert 4900 < len(script) <= module.MAX_SCRIPT_LENGTH
    assert script.endswith("This is a sentence.")


def test_unusable_script_is_requested_again(youtube, monkeypatch):
    answer(monkeypatch, "***", "Fine now.")
    assert youtube.generate_script() == "Fine now."

    answer(monkeypatch, "***")
    with pytest.raises(VideoGenerationError, match="no usable script"):
        youtube.generate_script()


@pytest.mark.parametrize("step", ["generate_topic", "generate_script", "generate_metadata", "generate_prompts"])
def test_empty_reply_is_requested_again(youtube, monkeypatch, step):
    # Thinking models run out of tokens now and then
    youtube.script = "A script."
    prompts = answer(monkeypatch, EmptyReplyError("empty"), "1. Fine")

    getattr(youtube, step)()

    assert "Fine" in str([youtube.subject, youtube.script, youtube.metadata, youtube.image_prompts])
    assert len(prompts) == (3 if step == "generate_metadata" else 2)


def test_endless_empty_replies(youtube, monkeypatch):
    youtube.subject, youtube.script = "Why cats sleep", "Cats sleep. A lot."
    answer(monkeypatch, EmptyReplyError("empty"))

    assert youtube.generate_metadata() == {
        "title": "Why cats sleep", "description": "Cats sleep. A lot.",
    }
    with pytest.raises(VideoGenerationError, match="no usable topic"):
        youtube.generate_topic()
    with pytest.raises(VideoGenerationError, match="no usable script"):
        youtube.generate_script()


def test_connection_errors_are_not_retried(youtube, monkeypatch):
    prompts = answer(monkeypatch, LLMError("Could not connect"))
    with pytest.raises(LLMError):
        youtube.generate_script()
    assert len(prompts) == 1


# Title and description


def test_endless_too_long_titles(youtube, monkeypatch):
    # Issue 265
    long_title = "The amazing story of the smallest planet " * 4 + "#space"
    prompts = answer(monkeypatch, long_title, long_title, long_title, "A description")

    metadata = youtube.generate_metadata()

    assert len(prompts) == module.MAX_LLM_ATTEMPTS + 1
    assert metadata["description"] == "A description"
    assert 50 < len(metadata["title"]) <= 100
    assert long_title.startswith(metadata["title"])
    assert long_title[len(metadata["title"])] == " "


def test_retried_title_is_used(youtube, monkeypatch):
    answer(monkeypatch, "x " * 80, "Short one #space", "Text")
    assert youtube.generate_metadata()["title"] == "Short one #space"


@pytest.mark.parametrize(
    "raw, title",
    [
        ('"Quoted title #a"', "Quoted title #a"),
        ("Here is your title:\n\n**Real <b>title** #a\n\nEnjoy!", "Real btitle #a"),
        ("Title: Why \U0001F680 fly", "Why \U0001F680 fly"),
        ("# Heading", "Heading"),
        ("#shorts first", "#shorts first"),
    ],
)
def test_clean_title(youtube, raw, title):
    assert youtube._clean_title(raw) == title


@pytest.mark.parametrize(
    "text, limit, expected",
    [
        ("short", 100, "short"),
        ("one two three", 13, "one two three"),
        ("one two three", 12, "one two"),
        ("one two, three", 10, "one two"),
        ("日本の桜は春の象徴です", 5, "日本の桜は"),
        # Emojis count twice
        ("\U0001F600" * 10, 5, "\U0001F600" * 2),
    ],
)
def test_truncate(text, limit, expected):
    assert module._truncate(text, limit) == expected


def test_title_leaves_room_for_the_space_after_a_hashtag(youtube, monkeypatch):
    # The upload types a space after it, and 101 characters are too many
    exact = "x" * 94 + " #cats"
    assert len(exact) == 100
    answer(monkeypatch, exact, "Short #cats", "Text")
    assert youtube.generate_metadata()["title"] == "Short #cats"

    answer(monkeypatch, exact)
    assert youtube.generate_metadata()["title"] == "x" * 94

    fits = "x" * 93 + " #cats"
    answer(monkeypatch, fits)
    assert youtube.generate_metadata()["title"] == fits


def test_description_leaves_room_for_the_spaces_after_hashtags(youtube, monkeypatch):
    answer(monkeypatch, "Title", "Some text #tag\n" * 1000)
    description = youtube.generate_metadata()["description"]
    assert 4900 < len(module._close_hashtags(description)) <= 5000


def test_description_limits(youtube, monkeypatch):
    answer(monkeypatch, "Title", "<b>Line one\n\nline two " + "word " * 2000)
    description = youtube.generate_metadata()["description"]
    assert description.startswith("bLine one\n\nline two word")
    assert len(description) <= 5000


# Image prompts


@pytest.mark.parametrize(
    "reply",
    [
        '["A red cat.", "A blue [big] dog."]',
        '```json\n["A red cat.",\n "A blue [big] dog."]\n```',
        # The old cleanup returned this whole array as a single prompt
        'Sure! Here you go [1]:\n["A red cat.", "A blue [big] dog."]\nHave fun!',
        '{"image_prompts": ["A red cat.", "A blue [big] dog."]}',
        '{"prompts": [{"id": 1, "prompt": "A red cat."}, {"id": 2, "prompt": "A blue [big] dog."}]}',
        '[["A red cat.", "A blue [big] dog."]]',
        '["A red cat.", "A blue [big] dog.",]',
        '["A red cat.", "A blue [big] dog."',
        '[{"prompt": "A red cat."}, {"prompt": "A blue [big] dog."},]',
        "1. A red cat.\n2. **A blue [big] dog.**",
        # Only the longest one was used, so the whole video showed a single image
        '{"image_prompt_1": "A red cat.", "image_prompt_2": "A blue [big] dog."}',
        '{"image_prompts": {"1": "A red cat.", "2": "A blue [big] dog."}}',
        '{"opening": "A red cat.", "ending": "A blue [big] dog."}',
    ],
)
def test_parse_image_prompts(youtube, reply):
    assert youtube._parse_image_prompts(reply) == ["A red cat.", "A blue [big] dog."]


def test_other_fields_are_not_image_prompts(youtube):
    reply = '{"id": 1, "prompt": "A red cat sleeps in the sun.", "style": "photo"}'
    assert youtube._parse_image_prompts(reply) == ["A red cat sleeps in the sun."]


@pytest.mark.parametrize("length, count", [(1, 1), (240, 5), (4000, 10)])
def test_number_of_image_prompts(youtube, monkeypatch, length, count):
    # Issue 266: a script of 240 characters asked for "80.0" images
    youtube.script = "x" * length
    prompts = answer(monkeypatch, json.dumps([f"prompt {i}" for i in range(80)]))

    assert youtube.generate_prompts() == [f"prompt {i}" for i in range(count)]
    assert f"Generate {count} Image Prompts" in prompts[0]


def test_unparseable_image_prompts_fall_back_to_the_script(youtube, monkeypatch):
    youtube.subject = "Cats"
    youtube.script = "Cats sleep a lot. They're also fast. " + "And cute. " * 5
    prompts = answer(monkeypatch, "I cannot help with that.")

    image_prompts = youtube.generate_prompts()

    assert len(prompts) == module.MAX_LLM_ATTEMPTS
    assert image_prompts == ["Cats: Cats sleep a lot.", "Cats: They're also fast."]


# Whole pipeline


def test_missing_api_key_is_reported_before_any_work(root, monkeypatch, youtube):
    (root / "config.json").write_text("{}")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    prompts = answer(monkeypatch, "text")

    with pytest.raises(VideoGenerationError, match="nanobanana2_api_key"):
        youtube.generate_video(None)
    assert prompts == []


def test_llm_failure_is_reported(youtube, monkeypatch):
    answer(monkeypatch, LLMError("Could not connect to Ollama"))
    with pytest.raises(VideoGenerationError, match="topic failed: Could not connect to Ollama"):
        youtube.generate_video(None)


def test_second_video_starts_empty(youtube, monkeypatch):
    # The images of the first video stayed in the list, but their files were removed
    youtube.images = ["/gone.png"]
    youtube.video_path = "/gone.mp4"
    answer(monkeypatch, LLMError("stop"))
    with pytest.raises(VideoGenerationError):
        youtube.generate_video(None)
    assert youtube.images == []
    assert youtube.video_path is None


# Cache


def test_videos_are_stored_per_account(root, youtube):
    # The old version wrote {"videos": []}, which nothing else could read
    assert youtube.get_videos() == []

    for account_id in ("yt-0", "yt-1"):
        cache.add_account("youtube", {"id": account_id, "nickname": account_id})
    youtube.add_video({"title": "one \U0001F600"})
    youtube.add_video({"title": "two"})

    assert [video["title"] for video in youtube.get_videos()] == ["one \U0001F600", "two"]
    assert "videos" not in cache.get_account("youtube", "yt-0")
