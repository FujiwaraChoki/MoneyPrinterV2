# RUN THIS N AMOUNT OF TIMES
import signal
import sys

if __name__ == "__main__":
    # There is nothing to clean up yet while the slow imports below are running, so
    # Ctrl+C may end the job at once. Ctrl+Break is how the app stops a job on Windows.
    for name in ("SIGINT", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), signal.SIG_DFL)

from status import error, success, warning
from config import assert_folder_structure
from llm_provider import describe_missing_model, find_model, select_model
from pipeline import run_account, run_schedule

USAGE = (
    "Usage: python src/cron.py <twitter|youtube> <account UUID> [model]\n"
    "       python src/cron.py schedule <schedule ID> [model]"
)


def main() -> None:
    """
    Posts to Twitter or uploads a YouTube Short for one account, or runs a schedule of
    the app, without asking anything. Exits with status 1 and a message if that is not
    possible.

    Command-line arguments:
        sys.argv[1]: The purpose, either "twitter", "youtube" or "schedule".
        sys.argv[2]: The account UUID, or the ID of the schedule.
        sys.argv[3]: Optional language model. Defaults to the one in config.json.

    Returns:
        None
    """
    if len(sys.argv) < 3:
        error(USAGE)
        sys.exit(1)

    purpose = sys.argv[1]
    target_id = sys.argv[2].strip()

    if purpose not in ("twitter", "youtube", "schedule"):
        error(f"Invalid purpose '{purpose}'. {USAGE}")
        sys.exit(1)

    if not target_id:
        error("Account UUID cannot be empty.")
        sys.exit(1)

    try:
        if len(sys.argv) > 3:
            select_model(sys.argv[3])
        if not find_model():
            error(f"{describe_missing_model()} Or pass it as third argument.")
            sys.exit(1)

        assert_folder_structure()

        if purpose == "schedule":
            success(run_schedule(target_id))
        else:
            success(run_account(purpose, target_id))
    except KeyboardInterrupt:
        warning(f"The {purpose} job was stopped.")
        sys.exit(130)
    except Exception as e:
        error(f"The {purpose} job failed: {str(e) or type(e).__name__}")
        sys.exit(1)


if __name__ == "__main__":
    for name in ("SIGINT", "SIGBREAK", "SIGTERM"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), signal.default_int_handler)

    main()
