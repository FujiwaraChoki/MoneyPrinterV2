# RUN THIS N AMOUNT OF TIMES
import signal
import sys

if __name__ == "__main__":
    # There is nothing to clean up yet while the slow imports below are running, so
    # Ctrl+C may end the job at once. Ctrl+Break is how the app stops a job on Windows.
    for name in ("SIGINT", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), signal.SIG_DFL)

from status import error, info, success, warning
from cache import check_account, get_account
from config import assert_folder_structure, get_ollama_model, get_verbose
from output import save_video
from classes.Tts import TTS
from classes.Twitter import Twitter
from classes.YouTube import YouTube
from llm_provider import select_model
from post_bridge_integration import maybe_crosspost_youtube_short
from utils import rem_temp_files

USAGE = "Usage: python src/cron.py <twitter|youtube> <account UUID> [Ollama model]"


def post_to_twitter(account: dict) -> None:
    """
    Generates and publishes a post.

    Args:
        account (dict): The cached Twitter account

    Returns:
        None
    """
    if get_verbose():
        info("Initializing Twitter...")

    twitter = Twitter(
        account["id"],
        account["nickname"],
        account["firefox_profile"],
        account["topic"],
    )
    try:
        twitter.post()
    finally:
        twitter.quit()

    if get_verbose():
        success("Done posting.")


def upload_short(account: dict) -> None:
    """
    Generates a Short, uploads it and cross-posts it via Post Bridge. If the
    upload fails, the video is kept in the output folder.

    Args:
        account (dict): The cached YouTube account

    Returns:
        None

    Raises:
        RuntimeError: If the video could not be generated or uploaded.
    """
    if get_verbose():
        info("Initializing YouTube...")

    youtube = YouTube(
        account["id"],
        account["nickname"],
        account["firefox_profile"],
        account["niche"],
        account["language"],
        channel_id=account.get("channel_id"),
    )
    video_path = youtube.generate_video(TTS())
    title = youtube.metadata.get("title", "")

    uploaded = False
    try:
        uploaded = youtube.upload_video()
    finally:
        youtube.quit()
        if not uploaded:
            info(f"The video was kept at {save_video(video_path, title)}")

    if not uploaded:
        raise RuntimeError("YouTube upload failed. Skipping Post Bridge cross-post.")

    if get_verbose():
        success("Uploaded Short.")

    # A failed cross-post only warns: the Short itself is online, and running
    # the job again would upload another one.
    maybe_crosspost_youtube_short(
        video_path=youtube.video_path,
        title=title,
        interactive=False,
    )


def main() -> None:
    """
    Posts to Twitter or uploads a YouTube Short for one account, without asking
    anything. Exits with status 1 and a message if that is not possible.

    Command-line arguments:
        sys.argv[1]: The purpose, either "twitter" or "youtube".
        sys.argv[2]: The account UUID.
        sys.argv[3]: Optional Ollama model. Defaults to `ollama_model` in config.json.

    Returns:
        None
    """
    actions = {"twitter": post_to_twitter, "youtube": upload_short}

    if len(sys.argv) < 3:
        error(USAGE)
        sys.exit(1)

    purpose = sys.argv[1]
    account_id = sys.argv[2].strip()

    if purpose not in actions:
        error(f"Invalid purpose '{purpose}'. {USAGE}")
        sys.exit(1)

    if not account_id:
        error("Account UUID cannot be empty.")
        sys.exit(1)

    try:
        model = sys.argv[3] if len(sys.argv) > 3 else get_ollama_model()
        if not model:
            error("No Ollama model specified. Pass it as third argument or set ollama_model in config.json.")
            sys.exit(1)

        assert_folder_structure()

        account = get_account(purpose, account_id)
        if account is None:
            error(f"There is no {purpose} account with the UUID '{account_id}'.")
            sys.exit(1)
        check_account(purpose, account)

        select_model(model)
        actions[purpose](account)
    except KeyboardInterrupt:
        warning(f"The {purpose} job was stopped.")
        sys.exit(130)
    except Exception as e:
        error(f"The {purpose} job failed: {str(e) or type(e).__name__}")
        sys.exit(1)
    finally:
        rem_temp_files()


if __name__ == "__main__":
    for name in ("SIGINT", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), signal.default_int_handler)

    main()
