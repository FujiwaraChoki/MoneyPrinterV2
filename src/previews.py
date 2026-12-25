"""
A Short before it is a video: the script, the photos, the voice and when each word is said.

The hosted version shows it to people who have not paid yet, because the browser can play
these parts without a video being rendered. A Short with the same topic is made of them
later, so it is the one they have seen. Every user has at most one, in "preview".
"""

import json
import os
import re
import shutil
import time

from contextlib import suppress

import soundfile as sf

from PIL import Image

from cache import write_json
from config import get_data_dir

FILE_PATTERN = re.compile(r"[0-9a-f]{8}-(?:\d{1,2}\.jpg|voice\.mp3)")
# Of the voice. The page draws them.
LOUDNESS_PER_SECOND = 12


def _get_folder() -> str:
    """
    Gets where the preview of the current user is.

    Returns:
        path (str): The folder, which does not have to exist
    """
    return os.path.join(get_data_dir(), "preview")


def find_file(name: str) -> str | None:
    """
    Gets a file of the preview.

    Args:
        name (str): The name in the preview, which can come from a request

    Returns:
        path (str | None): The path, None if there is no such file
    """
    path = os.path.join(_get_folder(), name)
    return path if FILE_PATTERN.fullmatch(name) and os.path.isfile(path) else None


def load_preview() -> dict | None:
    """
    Gets the preview.

    Returns:
        preview (dict | None): What save_preview() stored, None if there is none
    """
    try:
        with open(os.path.join(_get_folder(), "preview.json"), encoding="utf-8") as file:
            preview = json.load(file)
    except (OSError, ValueError):
        return None
    return preview if isinstance(preview, dict) and preview.get("scenes") else None


def find_preview(account_id: str, topic: str | None) -> dict | None:
    """
    Gets the preview if it is complete and about this topic.

    Args:
        account_id (str): The ID of the account
        topic (str | None): The topic

    Returns:
        preview (dict | None): The preview
    """
    preview = load_preview()
    if not preview or not preview["is_ready"] or not topic:
        return None
    is_same = preview["account_id"] == account_id and preview["topic"] == " ".join(topic.split())
    is_whole = all(find_file(scene["image"]) for scene in preview["scenes"])
    return preview if is_same and is_whole else None


def get_loudness(path: str) -> list[int]:
    """
    Measures how loud a voice is over time.

    Args:
        path (str): The audio file

    Returns:
        loudness (list[int]): From 0 to 100, LOUDNESS_PER_SECOND times per second
    """
    samples, rate = sf.read(path, dtype="float32", always_2d=True)
    size = max(1, rate // LOUDNESS_PER_SECOND)
    levels = [float((samples[at:at + size] ** 2).mean() ** 0.5) for at in range(0, len(samples), size)]
    highest = max(levels, default=0) or 1
    return [round(level / highest * 100) for level in levels]


def save_preview(youtube, preview_id: str, is_ready: bool = False) -> None:
    """
    Stores what is finished so far, so that the page can show it already.

    Args:
        youtube (YouTube): The instance that makes the preview
        preview_id (str): 8 hexadecimal digits, new for every preview
        is_ready (bool): Whether nothing will change anymore

    Returns:
        None
    """
    folder = _get_folder()
    os.makedirs(folder, mode=0o700, exist_ok=True)

    images: dict[str, str] = {}
    for index, scene in enumerate(youtube.scenes):
        if not scene.image_path or scene.image_path in images:
            continue
        name = f"{preview_id}-{index}.jpg"
        images[scene.image_path] = name
        path = os.path.join(folder, name)
        if not os.path.exists(path):
            with Image.open(scene.image_path) as image:
                # The page may ask for it at any moment
                image.convert("RGB").save(f"{path}.tmp", "JPEG", quality=88)
            os.replace(f"{path}.tmp", path)

    voice, loudness = "", []
    if youtube.tts_path:
        voice = f"{preview_id}-voice.mp3"
        path = os.path.join(folder, voice)
        if not os.path.exists(path):
            samples, rate = sf.read(youtube.tts_path, dtype="float32")
            sf.write(f"{path}.tmp", samples, rate, format="MP3")
            os.replace(f"{path}.tmp", path)
        loudness = get_loudness(youtube.tts_path)

    write_json(os.path.join(folder, "preview.json"), {
        "id": preview_id,
        "is_ready": is_ready,
        "account_id": youtube._account_uuid,
        "topic": youtube.subject,
        "script": youtube.script,
        "scenes": [
            {"narration": scene.narration, "image_prompt": scene.image_prompt,
             "image": images.get(scene.image_path, ""), "start": scene.start, "end": scene.end}
            for scene in youtube.scenes
        ],
        "credits": youtube.credits,
        "voice": voice,
        "loudness": loudness,
        "words": youtube.words,
    })

    if is_ready:
        for name in os.listdir(folder):
            if name != "preview.json" and not name.startswith(f"{preview_id}-"):
                with suppress(OSError):
                    os.remove(os.path.join(folder, name))


def delete_preview(older_than: float = 0) -> None:
    """
    Deletes the preview.

    Args:
        older_than (float): Only if it was made more than this many seconds ago

    Returns:
        None
    """
    folder = _get_folder()
    with suppress(FileNotFoundError):
        if time.time() - os.path.getmtime(folder) >= older_than:
            shutil.rmtree(folder, ignore_errors=True)
