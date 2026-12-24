import json
import os
import re
import secrets
import shutil

from datetime import datetime
from typing import List, Optional

from cache import get_cache_path, locked, write_json
from config import get_data_dir
from constants import CHECK_STUDIO_MESSAGE
from status import warning

# Used as a folder name, and arrives from the dashboard and the command line
ID_PATTERN = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{6}")

STATUSES = ("draft", "publishing", "published", "failed")

FILES = {"video": "video.mp4", "thumbnail": "thumbnail.jpg"}

# Limits of YouTube, in UTF-16 units
MAX_TITLE_LENGTH = 100
MAX_DESCRIPTION_LENGTH = 5000

# What update_draft() may change
TEXT_FIELDS = ("topic", "title", "description", "script", "url", "error")
EDITABLE_FIELDS = (*TEXT_FIELDS, "tags", "status")

PUBLISHING_MESSAGE = "This draft is being published right now."
INTERRUPTED_MESSAGE = f"Publishing was interrupted. {CHECK_STUDIO_MESSAGE}"


class DraftError(RuntimeError):
    """
    Raised when a draft cannot be created, changed or deleted.
    """


class DraftNotFoundError(DraftError):
    """
    Raised when there is no draft with an ID, or a file of it is missing.
    """


def get_output_dir() -> str:
    """
    Gets the folder finished videos are kept in, one folder per draft.

    Returns:
        path (str): The path to the output folder
    """
    return os.path.join(get_data_dir(), "output")


def _locked_drafts():
    """
    Locks all drafts, across threads and processes. The lock file is not kept inside of
    the drafts, because a folder with an open file cannot be deleted on Windows.

    Returns:
        lock (ContextManager): The lock
    """
    return locked(os.path.join(get_cache_path(), "drafts.json"))


def _get_folder(draft_id: str) -> str:
    """
    Gets the folder of a draft.

    Args:
        draft_id (str): The draft ID

    Returns:
        path (str): The path, which does not have to exist

    Raises:
        DraftNotFoundError: If this cannot be the ID of a draft
    """
    if not isinstance(draft_id, str) or not ID_PATTERN.fullmatch(draft_id):
        raise DraftNotFoundError(f"'{draft_id}' is not the ID of a draft.")

    return os.path.join(get_output_dir(), draft_id)


def _length(text: str) -> int:
    """
    Counts characters like YouTube does.

    Args:
        text (str): The text

    Returns:
        length (int): The number of UTF-16 units, an emoji counts as two
    """
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def _check_fields(fields: dict) -> dict:
    """
    Checks the new values of a draft.

    Args:
        fields (dict): The fields to change

    Returns:
        fields (dict): The cleaned fields

    Raises:
        ValueError: If a field is unknown or its value is not usable
    """
    checked = dict(fields)

    unknown = sorted(set(fields) - set(EDITABLE_FIELDS))
    if unknown:
        raise ValueError(f"A draft has no editable field '{unknown[0]}'.")

    for name in TEXT_FIELDS:
        if name in fields and not isinstance(fields[name], str):
            raise ValueError(f"The {name} must be a text.")

    if "title" in fields:
        checked["title"] = " ".join(fields["title"].split())
        if not checked["title"]:
            raise ValueError("The title cannot be empty.")
        if _length(checked["title"]) > MAX_TITLE_LENGTH:
            raise ValueError(f"The title is longer than {MAX_TITLE_LENGTH} characters.")

    if _length(fields.get("description", "")) > MAX_DESCRIPTION_LENGTH:
        raise ValueError(f"The description is longer than {MAX_DESCRIPTION_LENGTH} characters.")

    if "tags" in fields:
        checked["tags"] = _clean_tags(fields["tags"])

    if fields.get("status", "draft") not in STATUSES:
        raise ValueError(f"The status must be one of: {', '.join(STATUSES)}.")

    return checked


def _clean_tags(tags: object) -> List[str]:
    """
    Removes empty and repeated tags.

    Args:
        tags (object): The tags

    Returns:
        tags (List[str]): The usable tags, in the same order

    Raises:
        ValueError: If it is not a list of texts
    """
    if not isinstance(tags, (list, tuple)) or not all(isinstance(tag, str) for tag in tags):
        raise ValueError("The tags must be a list of texts.")

    cleaned = (" ".join(tag.split()) for tag in tags)
    return list(dict.fromkeys(tag for tag in cleaned if tag))


def _create_thumbnail(video_path: str, thumbnail_path: str) -> None:
    """
    Takes the thumbnail out of a video. A draft works without one, so a problem is only
    reported.

    Args:
        video_path (str): The video
        thumbnail_path (str): The JPEG file to write

    Returns:
        None
    """
    try:
        # Takes a second to import, and listing drafts does not need it
        from video import extract_thumbnail

        extract_thumbnail(video_path, thumbnail_path)
    except Exception as e:
        warning(f"Could not create the thumbnail of the video: {e}")


def create_draft(youtube) -> dict:
    """
    Moves the finished video of a YouTube instance out of the temporary `.mp` folder,
    which is emptied before the next video, into a new draft.

    Args:
        youtube (YouTube): The instance, after generate_video(). Its video_path is
            changed to the new place.

    Returns:
        draft (dict): The new draft

    Raises:
        DraftError: If there is no video or it cannot be moved
    """
    video_path = youtube.video_path
    if not video_path or not os.path.isfile(video_path):
        raise DraftError(f"There is no finished video at {video_path}.")

    metadata = youtube.metadata or {}
    now = datetime.now().astimezone()
    draft = {
        "id": f"{now.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}",
        "account_id": youtube._account_uuid,
        "account_nickname": youtube._account_nickname,
        "created": now.isoformat(timespec="seconds"),
        "status": "draft",
        "topic": youtube.subject or "",
        "title": metadata.get("title") or "",
        "description": metadata.get("description") or "",
        "tags": _clean_tags(metadata.get("tags") or []),
        "script": youtube.script or "",
        "url": "",
        "error": "",
    }

    folder = _get_folder(draft["id"])
    # Nobody sees the folder before it is complete
    unfinished = os.path.join(get_output_dir(), f".new-{draft['id']}")

    try:
        os.makedirs(unfinished)
        _create_thumbnail(video_path, os.path.join(unfinished, FILES["thumbnail"]))
        write_json(os.path.join(unfinished, "draft.json"), draft)
        # Last, so that the video stays where it is if anything before fails
        shutil.move(video_path, os.path.join(unfinished, FILES["video"]))
        os.replace(unfinished, folder)
    except OSError as e:
        if os.path.isfile(video_path):
            shutil.rmtree(unfinished, ignore_errors=True)
            kept_path = video_path
        else:
            kept_path = os.path.join(unfinished, FILES["video"])
        raise DraftError(f"Could not save the draft: {e}. The video is at {kept_path}.") from e

    youtube.video_path = os.path.join(folder, FILES["video"])

    return draft


def _read_draft(draft_id: str) -> Optional[dict]:
    """
    Reads a draft. The lock does not have to be held.

    Args:
        draft_id (str): A valid draft ID

    Returns:
        draft (dict | None): The draft with all fields, None if there is none
    """
    try:
        with open(os.path.join(_get_folder(draft_id), "draft.json"), encoding="utf-8") as file:
            content = json.load(file)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except (OSError, ValueError) as e:
        warning(f"The draft {draft_id} cannot be read: {e}")
        return None

    if not isinstance(content, dict):
        warning(f"The draft {draft_id} cannot be read: its draft.json is not an object.")
        return None

    defaults = {
        "account_id": "", "account_nickname": "", "created": "", "status": "draft",
        "topic": "", "title": "", "description": "", "tags": [], "script": "", "url": "", "error": "",
    }
    # The folder decides about the ID, someone may have copied it by hand
    return {**defaults, **content, "id": draft_id}


def list_drafts() -> List[dict]:
    """
    Gets all drafts, including the published ones.

    Returns:
        drafts (List[dict]): The drafts, newest first
    """
    try:
        names = os.listdir(get_output_dir())
    except FileNotFoundError:
        return []

    # The IDs start with the time
    names = sorted(filter(ID_PATTERN.fullmatch, names), reverse=True)
    drafts = [_read_draft(name) for name in names]
    return [draft for draft in drafts if draft is not None]


def get_draft(draft_id: str) -> Optional[dict]:
    """
    Gets a single draft.

    Args:
        draft_id (str): The draft ID

    Returns:
        draft (dict | None): The draft, None if there is no such draft
    """
    try:
        return _read_draft(draft_id)
    except DraftNotFoundError:
        return None


def update_draft(draft_id: str, **fields) -> dict:
    """
    Changes a draft.

    Args:
        draft_id (str): The draft ID
        **fields: New values for topic, title, description, tags, script, status, url
            or error

    Returns:
        draft (dict): The changed draft

    Raises:
        DraftNotFoundError: If there is no such draft
        ValueError: If a field is unknown or its value is not usable
    """
    changes = _check_fields(fields)

    with _locked_drafts():
        draft = _read_draft(draft_id)
        if draft is None:
            raise DraftNotFoundError(f"There is no draft with the ID '{draft_id}'.")

        draft.update(changes)
        write_json(os.path.join(_get_folder(draft_id), "draft.json"), draft)

    return draft


def check_editable(draft: dict) -> None:
    """
    Checks that a change of the texts of a draft would still reach YouTube.

    Args:
        draft (dict): The draft

    Returns:
        None

    Raises:
        DraftError: If it is being published or online already
    """
    if draft["status"] == "publishing":
        raise DraftError(PUBLISHING_MESSAGE)
    if draft["status"] == "published":
        raise DraftError("This Short is already on YouTube. Edit it there.")


def edit_draft(draft_id: str, **fields) -> dict:
    """
    Changes a draft for the user, unless that would have no effect anymore.

    Args:
        draft_id (str): The draft ID
        **fields: See update_draft()

    Returns:
        draft (dict): The changed draft

    Raises:
        DraftNotFoundError: If there is no such draft
        DraftError: If it is being published or online already
        ValueError: If a field is unknown or its value is not usable
    """
    with _locked_drafts():
        draft = _read_draft(draft_id)
        if draft is not None:
            check_editable(draft)

        return update_draft(draft_id, **fields)


def delete_draft(draft_id: str) -> None:
    """
    Deletes a draft with its video. A video that is online stays there.

    Args:
        draft_id (str): The draft ID

    Returns:
        None

    Raises:
        DraftNotFoundError: If there is no such draft
        DraftError: If it is being published or its files are in use
    """
    folder = _get_folder(draft_id)

    with _locked_drafts():
        if not os.path.isdir(folder):
            raise DraftNotFoundError(f"There is no draft with the ID '{draft_id}'.")

        draft = _read_draft(draft_id)
        if draft is not None and draft["status"] == "publishing":
            raise DraftError(PUBLISHING_MESSAGE)

        # Renamed first: a folder that is only deleted halfway would still be listed
        trash = os.path.join(get_output_dir(), f".deleted-{draft_id}")
        try:
            os.replace(folder, trash)
        except OSError as e:
            raise DraftError(f"Could not delete the draft, its files may be in use: {e}") from e

        try:
            shutil.rmtree(trash)
        except OSError as e:
            warning(f"Some files of the draft are left in {trash}: {e}")


def draft_file(draft_id: str, kind: str) -> str:
    """
    Gets a file of a draft.

    Args:
        draft_id (str): The draft ID
        kind (str): "video" or "thumbnail"

    Returns:
        path (str): The path of the existing file

    Raises:
        ValueError: If the kind is unknown
        DraftNotFoundError: If there is no such draft or file
    """
    if kind not in FILES:
        raise ValueError(f"A draft has no file '{kind}', only: {', '.join(FILES)}.")

    path = os.path.join(_get_folder(draft_id), FILES[kind])
    if not os.path.isfile(path):
        raise DraftNotFoundError(f"The draft '{draft_id}' has no {kind}.")

    return path


def fail_interrupted_drafts() -> int:
    """
    Marks the drafts as failed whose publishing was ended by a crash. Must only be
    called while nothing can be publishing, see scheduler.recover_drafts().

    Returns:
        count (int): How many drafts were changed
    """
    count = 0
    for draft in list_drafts():
        if draft["status"] == "publishing":
            update_draft(draft["id"], status="failed", error=INTERRUPTED_MESSAGE)
            count += 1

    return count
