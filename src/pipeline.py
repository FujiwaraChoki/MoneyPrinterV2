"""
Everything that generates or publishes something. The menu, the command line, the
scheduled jobs and the dashboard all use these functions, so that they behave the same.
"""

from contextlib import suppress
from typing import Callable, Dict, Optional
from uuid import uuid4

import drafts
import previews
import schedules

from accounts import check_firefox_access
from cache import check_account, get_account
from classes.Tts import TTS
from classes.Twitter import Twitter, get_tweet_length
from classes.YouTube import YouTube
from constants import TWITTER_MAX_LENGTH
from drafts import INTERRUPTED_MESSAGE, DraftError
from post_bridge_integration import maybe_crosspost_youtube_short
from scheduler import exclusive_work
from status import info, warning
from utils import fetch_songs, rem_temp_files

ProgressCallback = Callable[[str, float, str], None]

WAITING_MESSAGE = "Waiting for other work to finish"

_tts: Dict[str, TTS] = {}


class PipelineError(RuntimeError):
    """
    Raised when something could not be generated or published. The message is meant for
    the user.
    """


def _describe(err: BaseException) -> str:
    """
    Gets the message of an exception.

    Args:
        err (BaseException): The exception

    Returns:
        message (str): The message, or the type if there is none
    """
    # str() of a KeyError would show the quotes around the text
    if type(err) is KeyError and err.args:
        return str(err.args[0])

    return str(err) or type(err).__name__


def _get_tts(language: str) -> TTS:
    """
    Creates the text-to-speech instance on first use and keeps it, so that the model is
    loaded only once for all videos of a session.

    Args:
        language (str): The language of the account

    Returns:
        tts (TTS): The TTS instance
    """
    if language not in _tts:
        _tts[language] = TTS(language)

    return _tts[language]


def _load_account(platform: str, account_id: str) -> dict:
    """
    Gets an account that has everything needed to use it.

    Args:
        platform (str): "youtube" or "twitter"
        account_id (str): The account UUID

    Returns:
        account (dict): The account

    Raises:
        PipelineError: If there is no such account or a field is missing
    """
    account = get_account(platform, account_id)
    if account is None:
        raise PipelineError(f"There is no {platform} account with the UUID '{account_id}'.")

    try:
        check_account(platform, account)
    except ValueError as e:
        raise PipelineError(str(e)) from e

    return account


def _create_youtube(account: dict, on_progress: Optional[ProgressCallback]) -> YouTube:
    """
    Creates the YouTube automation of an account.

    Args:
        account (dict): The account
        on_progress (Callable | None): Gets the stage, its fraction and a message

    Returns:
        youtube (YouTube): The instance, without an open browser
    """
    return YouTube(
        account["id"],
        account["nickname"],
        account["firefox_profile"],
        account["niche"],
        account["language"],
        channel_id=account.get("channel_id"),
        persona=account.get("persona") or "",
        on_progress=on_progress,
    )


def _create_twitter(account: dict) -> Twitter:
    """
    Creates the Twitter bot of an account.

    Args:
        account (dict): The account

    Returns:
        twitter (Twitter): The bot, without an open browser
    """
    return Twitter(
        account["id"],
        account["nickname"],
        account["firefox_profile"],
        account["topic"],
        persona=account.get("persona") or "",
    )


def _waiter(stage: str, on_progress: Optional[ProgressCallback]) -> Optional[Callable[[], None]]:
    """
    Reports that a job is waiting for its turn, which also gives the dashboard the chance
    to cancel it.

    Args:
        stage (str): The first stage of the job
        on_progress (Callable | None): Gets the stage, its fraction and a message

    Returns:
        on_wait (Callable | None): For exclusive_work()
    """
    if on_progress is None:
        return None

    return lambda: on_progress(stage, 0.0, WAITING_MESSAGE)


def create_short(
    account_id: str,
    topic: Optional[str] = None,
    on_progress: Optional[ProgressCallback] = None,
) -> dict:
    """
    Generates a Short and saves it as a draft.

    Args:
        account_id (str): The UUID of a YouTube account
        topic (str | None): The topic. When None, the language model finds one that fits
            the niche of the account.
        on_progress (Callable | None): Gets the stage, its fraction (0 to 1) and a message

    Returns:
        draft (dict): The new draft

    Raises:
        PipelineError: If the video could not be generated
    """
    account = _load_account("youtube", account_id)

    with exclusive_work(_waiter("topic", on_progress)):
        rem_temp_files()
        try:
            # Music is optional, this never fails because of the download
            fetch_songs()
            youtube = _create_youtube(account, on_progress)
            preview = previews.find_preview(account_id, topic)
            youtube.generate_video(_get_tts(account["language"]), topic=topic, preview=preview)
            draft = drafts.create_draft(youtube)
            if preview:
                # The same topic again is another video
                previews.delete_preview()
            return draft
        except Exception as e:
            raise PipelineError(_describe(e)) from e
        finally:
            rem_temp_files()


def create_preview(account_id: str, topic: str, on_progress: Optional[ProgressCallback] = None) -> dict:
    """
    Makes the script, the images and the voice of a Short. create_short() with the same
    topic makes a video of them later.

    Args:
        account_id (str): The UUID of a YouTube account
        topic (str): The topic
        on_progress (Callable | None): Gets the stage, its fraction (0 to 1) and a message.
            What is finished by then is in the preview already.

    Returns:
        preview (dict): See previews.py

    Raises:
        PipelineError: If there is no preview
    """
    account = _load_account("youtube", account_id)

    with exclusive_work(_waiter("script", on_progress)):
        rem_temp_files()
        try:
            youtube = _create_youtube(account, on_progress)
            preview_id = uuid4().hex[:8]
            youtube.generate_preview(
                _get_tts(account["language"]), topic, lambda: previews.save_preview(youtube, preview_id)
            )
            previews.save_preview(youtube, preview_id, is_ready=True)
            return previews.load_preview()
        except Exception as e:
            raise PipelineError(_describe(e)) from e
        finally:
            rem_temp_files()


def _fail_draft(draft_id: str, message: str) -> None:
    """
    Marks a draft as failed.

    Args:
        draft_id (str): The draft ID
        message (str): What went wrong

    Returns:
        None
    """
    try:
        drafts.update_draft(draft_id, status="failed", error=message)
    except (DraftError, OSError) as e:
        warning(f"Could not save the state of the draft: {e}")


def _upload(draft: dict, visibility: Optional[str], on_progress: Optional[ProgressCallback]) -> dict:
    """
    Uploads the video of a draft to YouTube. The work lock must be held.

    Args:
        draft (dict): The draft
        visibility (str | None): "unlisted", "private" or "public". None uses the
            configured one.
        on_progress (Callable | None): Gets the stage, its fraction and a message

    Returns:
        draft (dict): The published draft

    Raises:
        PipelineError: If the video was not uploaded
    """
    account = _load_account("youtube", draft["account_id"])
    check_firefox_access(account)
    video_path = drafts.draft_file(draft["id"], "video")

    # With the texts as they are now, they cannot be edited from here on
    draft = drafts.update_draft(draft["id"], status="publishing", error="")
    try:
        youtube = _create_youtube(account, on_progress)
        youtube.subject = draft["topic"]
        youtube.script = draft["script"]
        youtube.metadata = {name: draft[name] for name in ("title", "description", "tags")}
        youtube.video_path = video_path
        try:
            is_uploaded = youtube.upload_video(visibility)
        finally:
            youtube.quit()
    except Exception as e:
        _fail_draft(draft["id"], _describe(e))
        raise
    except BaseException:
        # Ctrl+C, or cancelled in the dashboard
        _fail_draft(draft["id"], INTERRUPTED_MESSAGE)
        raise

    if not is_uploaded:
        message = getattr(youtube, "upload_error", "") or "The upload to YouTube failed."
        _fail_draft(draft["id"], message)
        raise PipelineError(message)

    # The video is online. Nothing from here on may look like a failed upload, or it is
    # uploaded a second time.
    published = {"status": "published", "url": youtube.uploaded_video_url or "", "error": ""}
    try:
        return drafts.update_draft(draft["id"], **published)
    except (DraftError, OSError) as e:
        warning(f"The video is online, but the draft could not be updated: {e}")
        return {**draft, **published}


def publish_draft(
    draft_id: str,
    visibility: Optional[str] = None,
    on_progress: Optional[ProgressCallback] = None,
    interactive: bool = False,
) -> dict:
    """
    Uploads a draft to YouTube and cross-posts it via Post Bridge, if that is enabled. A
    failed cross-post is only noted in the draft, because the video itself is online.

    Args:
        draft_id (str): The draft ID
        visibility (str | None): "unlisted", "private" or "public". None uses the
            configured one.
        on_progress (Callable | None): Gets the stage, its fraction (0 to 1) and a message
        interactive (bool): Whether the cross-post may ask questions in the terminal

    Returns:
        draft (dict): The published draft

    Raises:
        PipelineError: If the draft cannot be published
    """
    requested = drafts.get_draft(draft_id)
    if requested is None:
        raise PipelineError(f"There is no draft with the ID '{draft_id}'.")

    with exclusive_work(_waiter("upload", on_progress)):
        # Nobody else is publishing now, so whoever started it is gone
        drafts.fail_interrupted_drafts()

        # Read again, another process may have published it in the meantime
        draft = drafts.get_draft(draft_id)
        if draft is None:
            raise PipelineError("The draft was deleted.")
        if draft["status"] == "published":
            raise PipelineError(f"This draft is already online: {draft['url'] or 'see YouTube Studio'}")
        if draft["status"] == "failed" and draft["error"] != requested["error"]:
            # It crashed, or failed while this was waiting. The video may be online, and
            # whoever asked for the upload does not know that yet.
            raise PipelineError(draft["error"])

        try:
            draft = _upload(draft, visibility, on_progress)
        except PipelineError:
            raise
        except Exception as e:
            raise PipelineError(_describe(e)) from e

    try:
        is_crossposted = maybe_crosspost_youtube_short(
            video_path=drafts.draft_file(draft_id, "video"),
            title=draft["title"],
            interactive=interactive,
        )
    except Exception as e:
        warning(f"The cross-post failed: {_describe(e)}")
        is_crossposted = False

    if is_crossposted is False:
        message = "The video is on YouTube, but the cross-post via Post Bridge failed."
        draft = {**draft, "error": message}
        with suppress(DraftError, OSError):
            draft = drafts.update_draft(draft_id, error=message)

    return draft


def generate_tweet(account_id: str) -> str:
    """
    Writes a post for a Twitter account without publishing it.

    Args:
        account_id (str): The UUID of a Twitter account

    Returns:
        text (str): The post

    Raises:
        PipelineError: If no post could be generated
    """
    account = _load_account("twitter", account_id)

    try:
        return _create_twitter(account).generate_post()
    except Exception as e:
        raise PipelineError(_describe(e)) from e


def publish_tweet(account_id: str, text: str) -> None:
    """
    Publishes a post on X.

    Args:
        account_id (str): The UUID of a Twitter account
        text (str): The post

    Returns:
        None

    Raises:
        PipelineError: If the text cannot be posted or X did not confirm it
    """
    account = _load_account("twitter", account_id)

    if not text.strip():
        raise PipelineError("There is no text to post.")
    # The bot would cut it, which nobody expects of a text they have read before
    length = get_tweet_length(text.strip())
    if length > TWITTER_MAX_LENGTH:
        raise PipelineError(
            f"The post is too long for X: {length} of {TWITTER_MAX_LENGTH} characters."
        )

    with exclusive_work():
        twitter = _create_twitter(account)
        try:
            twitter.post(text)
        except Exception as e:
            raise PipelineError(_describe(e)) from e
        finally:
            twitter.quit()


def run_account(platform: str, account_id: str, mode: str = "publish") -> str:
    """
    Does what a scheduled job does: creates and publishes something without any question.

    Args:
        platform (str): "youtube" or "twitter"
        account_id (str): The account UUID
        mode (str): "publish", or "draft" to only create a YouTube draft

    Returns:
        summary (str): What was done

    Raises:
        PipelineError: If it failed. A generated video is kept as a draft.
    """
    if mode == "publish":
        # Now, and not after a whole video was generated
        try:
            check_firefox_access(_load_account(platform, account_id))
        except ValueError as e:
            raise PipelineError(str(e)) from e

    if platform == "twitter":
        publish_tweet(account_id, generate_tweet(account_id))
        return "Posted to Twitter."

    # Held for both steps, so that nothing gets in between
    with exclusive_work():
        draft = create_short(account_id)
        info(f"The video was saved as draft {draft['id']}: {drafts.draft_file(draft['id'], 'video')}")
        if mode == "draft":
            return f"Created the draft {draft['id']}."

        draft = publish_draft(draft["id"])

    return f"Uploaded the Short: {draft['url'] or draft['title']}"


def run_schedule(schedule_id: str) -> str:
    """
    Runs a schedule once, right now, and writes down how it went.

    Args:
        schedule_id (str): The schedule ID

    Returns:
        summary (str): What was done

    Raises:
        PipelineError: If it failed or there is no such schedule
    """
    status = "failed: the job was stopped"

    with exclusive_work():
        # Read after waiting, it may have been changed or removed
        schedule = schedules.get_schedule(schedule_id)
        if schedule is None:
            raise PipelineError(f"There is no schedule with the ID '{schedule_id}'.")

        schedules.update_schedule(
            schedule_id, last_run=schedules.now_text(), last_status=schedules.RUNNING
        )
        try:
            summary = run_account(schedule["platform"], schedule["account_id"], schedule["mode"])
            status = schedules.SUCCESS
            return summary
        except PipelineError as e:
            status = f"failed: {e}"
            raise
        finally:
            try:
                schedules.update_schedule(schedule_id, last_status=status)
            except (KeyError, ValueError, OSError):
                # Removed in the meantime
                warning(f"Could not save the result of the schedule: {status}")
