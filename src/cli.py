"""
MPV2 without the menu: every command does one thing and asks no questions.

Exit codes: 0 done, 1 failed, 2 wrong arguments, 3 not found, 130 stopped with Ctrl+C.
"""
import argparse
import contextlib
import json
import os
import signal
import subprocess
import sys
import time

import accounts
import drafts
import schedules

from cache import check_account, get_accounts, remove_account
from config import ROOT_DIR, YOUTUBE_VISIBILITIES, ConfigError, assert_folder_structure
from status import error, info, success, warning

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_NOT_FOUND = 3
EXIT_INTERRUPTED = 130

# Text fields that are too long for a list
LONG_FIELDS = ("description", "script", "persona")


class CommandError(RuntimeError):
    """
    Raised to end a command with a message and an exit code.
    """

    def __init__(self, message: str, exit_code: int = EXIT_FAILED) -> None:
        """
        Creates the error.

        Args:
            message (str): What to tell the user
            exit_code (int): The exit code of the program

        Returns:
            None
        """
        super().__init__(message)
        self.exit_code = exit_code


# --- What the commands need more than once ---


def find_account(account_id: str, platform: str | None = None) -> tuple[str, dict]:
    """
    Finds an account.

    Args:
        account_id (str): The account UUID
        platform (str | None): Only accept an account of this platform

    Returns:
        found (tuple[str, dict]): The platform and the account

    Raises:
        CommandError: If there is no such account
    """
    try:
        found_platform, account = accounts.find_account(account_id)
    except KeyError as e:
        raise CommandError(e.args[0], EXIT_NOT_FOUND) from e

    if platform and platform != found_platform:
        raise CommandError(f"'{account_id}' is a {found_platform} account, not a {platform} one.")

    return found_platform, account


def find_draft(draft_id: str) -> dict:
    """
    Finds a draft.

    Args:
        draft_id (str): The draft ID

    Returns:
        draft (dict): The draft

    Raises:
        CommandError: If there is no such draft
    """
    draft = drafts.get_draft(draft_id)
    if draft is None:
        raise CommandError(f"There is no draft with the ID '{draft_id}'.", EXIT_NOT_FOUND)

    return draft


def recover_drafts() -> None:
    """
    Corrects drafts that a crash left in the middle of publishing. "drafts publish" does
    not need this, the pipeline notices it and warns before it uploads a second time.

    Returns:
        None
    """
    # Checked here first, because importing the scheduler takes a moment
    if any(draft["status"] == "publishing" for draft in drafts.list_drafts()):
        import scheduler

        scheduler.recover_drafts()


def with_video_path(draft: dict) -> dict:
    """
    Adds the place of the video to a draft.

    Args:
        draft (dict): The draft

    Returns:
        draft (dict): The draft with "video_path", None if the file is missing
    """
    try:
        return {**draft, "video_path": drafts.draft_file(draft["id"], "video")}
    except drafts.DraftNotFoundError:
        return {**draft, "video_path": None}


def with_next_run(schedule: dict) -> dict:
    """
    Adds the time of the next run to a schedule.

    Args:
        schedule (dict): The schedule

    Returns:
        schedule (dict): The schedule with "next_run", None if it is disabled
    """
    next_run = schedules.get_next_run(schedule)
    return {**schedule, "next_run": next_run.isoformat(timespec="minutes") if next_run else None}


def describe_account(platform: str, account: dict) -> dict:
    """
    Gets the settings of an account, without everything it has published.

    Args:
        platform (str): "youtube" or "twitter"
        account (dict): The account

    Returns:
        account (dict): The settings and the number of published videos or posts
    """
    history = "videos" if platform == "youtube" else "posts"
    settings = {name: value for name, value in account.items() if name != history}
    return {"platform": platform, **settings, "published": len(account.get(history) or [])}


def prepare_model(model: str | None) -> None:
    """
    Selects the language model of a command.

    Args:
        model (str | None): The model from the command line

    Returns:
        None

    Raises:
        CommandError: If the user has to choose one first
    """
    from llm_provider import describe_missing_model, find_model, select_model

    if model:
        select_model(model)
    if not find_model():
        raise CommandError(f"{describe_missing_model()} Or use --model.")


def show(items: list[dict], empty_message: str) -> None:
    """
    Prints items for people.

    Args:
        items (list[dict]): The items
        empty_message (str): Printed if there are none

    Returns:
        None
    """
    if not items:
        info(empty_message, False)

    for item in items:
        for name, value in item.items():
            if value in (None, "", []) or (len(items) > 1 and name in LONG_FIELDS):
                continue
            text = ", ".join(map(str, value)) if isinstance(value, list) else str(value)
            print(f"{name}: {text}")
        print()


# --- Commands. Each one returns what --json prints. ---


def sign_in_to_chatgpt(args: argparse.Namespace) -> dict:
    import chatgpt

    known = chatgpt.get_status()["accounts"]
    account_id = None if args.new or not known else known[-1]["id"]
    chatgpt.sign_in_from_terminal(account_id, open_browser=not args.no_browser)
    return {"email": chatgpt.get_status()["email"]}


def show_chatgpt(args: argparse.Namespace) -> dict:
    import chatgpt

    status = chatgpt.get_status()
    result = {
        "is_signed_in": status["is_signed_in"],
        "email": status["email"],
        "models": chatgpt.list_models() if status["can_use_plan"] else [],
    }
    if not args.json:
        if not status["is_signed_in"]:
            info(f"You are not signed in. {chatgpt.SIGN_IN_HINT}", False)
        else:
            info(f"Signed in as {status['email'] or 'a ChatGPT account'}.", False)
            info(f"Models: {', '.join(result['models']) or 'none, sign in again and allow the use of your plan'}", False)
            info(f"Usage: {chatgpt.USAGE_URL}", False)
    return result


def sign_out_of_chatgpt(args: argparse.Namespace) -> dict:
    import chatgpt

    is_revoked = chatgpt.sign_out()
    if is_revoked:
        success("You are signed out of ChatGPT.")
    else:
        warning(
            "You are signed out here, but OpenAI could not be told. Remove MoneyPrinterV2 in the "
            "settings of ChatGPT, under Security and login."
        )
    return {"is_revoked": is_revoked}


def list_accounts(args: argparse.Namespace) -> list[dict]:
    found = [
        describe_account(platform, account)
        for platform in accounts.PLATFORMS
        if args.platform in (None, platform)
        for account in get_accounts(platform)
    ]
    show(found, "There are no accounts. Add one with: accounts add")
    return found


def get_account_fields(args: argparse.Namespace) -> dict:
    """
    Gets the account fields that were given on the command line.

    Args:
        args (argparse.Namespace): The arguments

    Returns:
        fields (dict): The fields and their values
    """
    names = {name for platform_names in accounts.FIELDS.values() for name in platform_names}
    return {name: getattr(args, name) for name in names if getattr(args, name) is not None}


def add_account(args: argparse.Namespace) -> dict:
    account = accounts.create_account(args.platform, get_account_fields(args))
    success(f"Added the {args.platform} account {account['id']}")
    return describe_account(args.platform, account)


def edit_account(args: argparse.Namespace) -> dict:
    platform, _ = find_account(args.id)
    fields = get_account_fields(args)
    if not fields:
        raise CommandError("Nothing to change. See: accounts edit --help", EXIT_USAGE)

    account = accounts.edit_account(platform, args.id, fields)
    success(f"Changed the {platform} account {args.id}")
    return describe_account(platform, account)


def delete_account(args: argparse.Namespace) -> dict:
    platform, _ = find_account(args.id)
    remove_account(platform, args.id)
    success(f"Removed the {platform} account {args.id} and its schedules")
    return {"id": args.id, "removed": True}


def create_short(args: argparse.Namespace) -> dict:
    if args.visibility and not args.publish:
        raise CommandError("--visibility only makes sense together with --publish.", EXIT_USAGE)
    _, account = find_account(args.account, "youtube")
    check_account("youtube", account)
    if args.publish:
        accounts.check_firefox_access(account)
    prepare_model(args.model)

    # Slow to import, so this only happens when it is needed
    import pipeline

    draft = pipeline.create_short(args.account, topic=args.topic)
    video_path = drafts.draft_file(draft["id"], "video")
    success(f"Saved the video as draft {draft['id']}: {video_path}")
    if args.publish:
        try:
            draft = pipeline.publish_draft(draft["id"], visibility=args.visibility)
        except pipeline.PipelineError as e:
            raise CommandError(f"The draft {draft['id']} was not published: {e}") from e
        success(f"Published: {draft['url'] or draft['title']}")
    return with_video_path(draft)


def list_drafts(args: argparse.Namespace) -> list[dict]:
    recover_drafts()
    found = [
        with_video_path(draft)
        for draft in drafts.list_drafts()
        if args.status in (None, draft["status"])
    ]
    show(found, "There are no drafts. Create one with: short create")
    return found


def show_draft(args: argparse.Namespace) -> dict:
    recover_drafts()
    draft = with_video_path(find_draft(args.id))
    show([draft], "")
    return draft


def edit_draft(args: argparse.Namespace) -> dict:
    recover_drafts()
    find_draft(args.id)
    fields = {
        name: getattr(args, name)
        for name in ("title", "description")
        if getattr(args, name) is not None
    }
    if args.tags is not None:
        fields["tags"] = args.tags.split(",")
    if not fields:
        raise CommandError("Nothing to change. See: drafts edit --help", EXIT_USAGE)

    draft = drafts.edit_draft(args.id, **fields)
    success(f"Changed the draft {args.id}")
    return with_video_path(draft)


def publish_draft(args: argparse.Namespace) -> dict:
    find_draft(args.id)
    import pipeline

    draft = pipeline.publish_draft(args.id, visibility=args.visibility)
    success(f"Published: {draft['url'] or draft['title']}")
    return with_video_path(draft)


def delete_draft(args: argparse.Namespace) -> dict:
    recover_drafts()
    drafts.delete_draft(args.id)
    success(f"Deleted the draft {args.id}")
    return {"id": args.id, "deleted": True}


def create_tweet(args: argparse.Namespace) -> dict:
    find_account(args.account, "twitter")
    prepare_model(args.model)
    import pipeline

    text = pipeline.generate_tweet(args.account)
    print(text)
    if args.publish:
        pipeline.publish_tweet(args.account, text)
    return {"account_id": args.account, "text": text, "published": args.publish}


def publish_tweet(args: argparse.Namespace) -> dict:
    find_account(args.account, "twitter")
    import pipeline

    pipeline.publish_tweet(args.account, args.text)
    return {"account_id": args.account, "text": args.text, "published": True}


def list_schedules(args: argparse.Namespace) -> list[dict]:
    found = [with_next_run(schedule) for schedule in schedules.list_schedules()]
    show(found, "There are no schedules. Add one with: schedule add")
    warn_without_runner(found)
    return found


def warn_without_runner(found: list[dict]) -> None:
    """
    Tells the user if nothing would run the schedules.

    Args:
        found (list[dict]): The schedules

    Returns:
        None
    """
    import scheduler

    if any(schedule["enabled"] for schedule in found) and not scheduler.is_runner_open():
        warning(
            "Schedules only run while the app, the dashboard or 'python src/cli.py schedule run' "
            "is open. None of them is right now."
        )


def add_schedule(args: argparse.Namespace) -> dict:
    platform, _ = find_account(args.account)
    schedule = with_next_run(
        schedules.add_schedule(platform, args.account, args.times.split(","), args.mode)
    )
    success(f"Added the schedule {schedule['id']}. Next run: {schedule['next_run']}")
    warn_without_runner([schedule])
    return schedule


def edit_schedule(args: argparse.Namespace) -> dict:
    fields = {}
    if args.times is not None:
        fields["times"] = args.times.split(",")
    if args.mode is not None:
        fields["mode"] = args.mode
    if args.enabled is not None:
        fields["enabled"] = args.enabled
    if not fields:
        raise CommandError("Nothing to change. See: schedule edit --help", EXIT_USAGE)

    schedule = with_next_run(schedules.update_schedule(args.id, **fields))
    success(f"Changed the schedule {args.id}. Next run: {schedule['next_run'] or 'never'}")
    return schedule


def remove_schedule(args: argparse.Namespace) -> dict:
    schedules.remove_schedule(args.id)
    success(f"Removed the schedule {args.id}")
    return {"id": args.id, "removed": True}


def run_schedules(args: argparse.Namespace) -> dict:
    if args.id:
        if schedules.get_schedule(args.id) is None:
            raise schedules.ScheduleNotFoundError(args.id)
        prepare_model(args.model)
        import pipeline

        summary = pipeline.run_schedule(args.id)
        success(summary)
        return {"id": args.id, "summary": summary}

    prepare_model(args.model)
    import scheduler

    if scheduler.is_runner_open():
        info("Another MPV2 is already running the schedules. This one takes over when it closes.")
    else:
        info("Running the schedules. Keep this window open, press Ctrl+C to stop.")

    scheduler.start()
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print()
        with contextlib.suppress(KeyboardInterrupt):
            scheduler.shutdown()
    finally:
        scheduler.abort()

    return {"stopped": True}


def add_opt_out(args: argparse.Namespace) -> dict:
    from contacts import add_opt_out as remember

    is_added = remember(args.email)
    message = "will not receive any emails anymore" if is_added else "is already on the list"
    success(f"{args.email} {message}")
    return {"email": args.email.strip().lower(), "added": is_added}


def list_contacts(args: argparse.Namespace) -> dict:
    from contacts import get_contacted, get_opt_outs

    contacted, opt_outs = get_contacted(), get_opt_outs()
    show(contacted, "Nobody was contacted yet.")
    info("Opted out:", False)
    show(opt_outs, "Nobody.")
    return {"contacted": contacted, "opt_outs": opt_outs}


def open_dashboard(args: argparse.Namespace) -> dict:
    from web import run_dashboard

    run_dashboard(host=args.host, port=args.port, open_browser=not args.no_browser)
    return {"stopped": True}


def run_doctor(args: argparse.Namespace) -> dict:
    # In its own process, it only imports what it has checked before
    result = subprocess.run(
        [sys.executable, os.path.join(ROOT_DIR, "scripts", "preflight_local.py")],
        cwd=ROOT_DIR, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"}, encoding="utf-8", errors="replace",
    )
    print(result.stdout, end="")

    levels = {"[OK] ": "ok", "[WARN] ": "warning", "[FAIL] ": "failed"}
    checks = [
        {"level": level, "message": line.removeprefix(mark)}
        for line in result.stdout.splitlines()
        for mark, level in levels.items()
        if line.startswith(mark)
    ]
    args.exit_code = EXIT_OK if result.returncode == 0 else EXIT_FAILED
    return {"ready": result.returncode == 0, "checks": checks}


# --- Arguments ---


def add_command(group, name: str, action, help_text: str) -> argparse.ArgumentParser:
    """
    Adds a command.

    Args:
        group: The subparsers to add it to
        name (str): The name of the command
        action (Callable): Runs the command
        help_text (str): What it does

    Returns:
        parser (argparse.ArgumentParser): The parser for its arguments
    """
    parser = group.add_parser(name, help=help_text, description=help_text)
    parser.add_argument("--json", action="store_true", help="print the result as JSON, everything else goes to stderr")
    parser.set_defaults(action=action)
    return parser


def add_account_fields(parser: argparse.ArgumentParser) -> None:
    """
    Adds the options for the fields of an account.

    Args:
        parser (argparse.ArgumentParser): The parser

    Returns:
        None
    """
    parser.add_argument("--nickname", help="name of the account in MPV2")
    parser.add_argument("--firefox-profile", metavar="DIR", help="only needed to publish, default: firefox_profile in config.json")
    parser.add_argument("--niche", help="YouTube: what the videos are about")
    parser.add_argument("--language", help="YouTube: language of the videos (default: English)")
    parser.add_argument("--channel-id", metavar="ID", help="YouTube: channel to upload to, if there are several")
    parser.add_argument("--topic", help="Twitter: what the posts are about")
    parser.add_argument("--persona", metavar="TEXT", help="voice and style of the account")


def build_parser() -> argparse.ArgumentParser:
    """
    Builds the parser for all commands.

    Returns:
        parser (argparse.ArgumentParser): The parser
    """
    parser = argparse.ArgumentParser(
        prog="python src/cli.py", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(required=True, metavar="command")

    def add_group(name: str, help_text: str):
        group = commands.add_parser(name, help=help_text, description=help_text)
        return group.add_subparsers(required=True, metavar="action")

    model_help = "language model, default: the one in config.json"
    visibility_help = "default: youtube_visibility in config.json"

    group = add_group("accounts", "manage the YouTube and Twitter accounts")
    command = add_command(group, "list", list_accounts, "list the accounts")
    command.add_argument("--platform", choices=accounts.PLATFORMS)
    command = add_command(group, "add", add_account, "add an account")
    command.add_argument("--platform", choices=accounts.PLATFORMS, required=True)
    add_account_fields(command)
    command = add_command(group, "edit", edit_account, "change an account, an empty text removes an optional value")
    command.add_argument("id", help="account UUID")
    add_account_fields(command)
    command = add_command(group, "remove", delete_account, "remove an account and its schedules")
    command.add_argument("id", help="account UUID")

    group = add_group("chatgpt", "write texts with your ChatGPT plan")
    command = add_command(group, "login", sign_in_to_chatgpt, "sign in with ChatGPT in the browser")
    command.add_argument("--new", action="store_true", help="use another ChatGPT account than before")
    command.add_argument("--no-browser", action="store_true", help="only show the address to open")
    add_command(group, "status", show_chatgpt, "show who is signed in, and the models of the plan")
    add_command(group, "logout", sign_out_of_chatgpt, "sign out")

    group = add_group("short", "create YouTube Shorts")
    command = add_command(group, "create", create_short, "generate a Short and save it as a draft")
    command.add_argument("--account", required=True, metavar="ID", help="YouTube account UUID")
    command.add_argument("--topic", help="default: the language model finds one")
    command.add_argument("--publish", action="store_true", help="also upload it")
    command.add_argument("--visibility", choices=YOUTUBE_VISIBILITIES, help=f"with --publish, {visibility_help}")
    command.add_argument("--model", help=model_help)

    group = add_group("drafts", "review and publish generated Shorts")
    command = add_command(group, "list", list_drafts, "list the drafts, newest first")
    command.add_argument("--status", choices=drafts.STATUSES)
    command = add_command(group, "show", show_draft, "show a draft")
    command.add_argument("id", help="draft ID")
    command = add_command(group, "edit", edit_draft, "change the texts of a draft")
    command.add_argument("id", help="draft ID")
    command.add_argument("--title")
    command.add_argument("--description")
    command.add_argument("--tags", help="separated by commas")
    command = add_command(group, "publish", publish_draft, "upload a draft to YouTube")
    command.add_argument("id", help="draft ID")
    command.add_argument("--visibility", choices=YOUTUBE_VISIBILITIES, help=visibility_help)
    command = add_command(group, "delete", delete_draft, "delete a draft and its video from this computer")
    command.add_argument("id", help="draft ID")

    group = add_group("tweet", "write and publish posts on X")
    command = add_command(group, "create", create_tweet, "write a post and print it")
    command.add_argument("--account", required=True, metavar="ID", help="Twitter account UUID")
    command.add_argument("--publish", action="store_true", help="also post it")
    command.add_argument("--model", help=model_help)
    command = add_command(group, "publish", publish_tweet, "post a text")
    command.add_argument("--account", required=True, metavar="ID", help="Twitter account UUID")
    command.add_argument("--text", required=True)

    group = add_group("schedule", "publish every day at fixed times")
    add_command(group, "list", list_schedules, "list the schedules")
    command = add_command(group, "add", add_schedule, "add a schedule, which publishes without asking")
    command.add_argument("--account", required=True, metavar="ID", help="account UUID")
    command.add_argument("--times", required=True, metavar="HH:MM", help="separated by commas, e.g. 10:00,16:00")
    command.add_argument("--mode", choices=schedules.MODES, default="publish",
                         help="draft: only create YouTube drafts (default: publish)")
    command = add_command(group, "edit", edit_schedule, "change a schedule")
    command.add_argument("id", help="schedule ID")
    command.add_argument("--times", metavar="HH:MM", help="separated by commas")
    command.add_argument("--mode", choices=schedules.MODES)
    command.add_argument("--enable", dest="enabled", action="store_true", default=None)
    command.add_argument("--disable", dest="enabled", action="store_false", default=None)
    command = add_command(group, "remove", remove_schedule, "remove a schedule")
    command.add_argument("id", help="schedule ID")
    command = add_command(group, "run", run_schedules,
                          "run the schedules at their times until Ctrl+C, or a single one right now")
    command.add_argument("id", nargs="?", help="only run this schedule, now and once")
    command.add_argument("--model", help=model_help)

    group = add_group("outreach", "manage who is contacted")
    command = add_command(group, "opt-out", add_opt_out, "never contact an address again")
    command.add_argument("email", help="an address, or @domain.com for everyone there")
    add_command(group, "contacts", list_contacts, "list who was contacted and who opted out")

    command = add_command(commands, "dashboard", open_dashboard, "open the dashboard in the browser")
    command.add_argument("--host", default="127.0.0.1", help="address to listen on (default: only this computer)")
    command.add_argument("--port", type=int, default=8765)
    command.add_argument("--no-browser", action="store_true", help="only start the server")

    add_command(commands, "doctor", run_doctor, "check the installation and the configuration")

    return parser


def run_command(args: argparse.Namespace) -> tuple[int, object]:
    """
    Runs a command and turns its problems into messages.

    Args:
        args (argparse.Namespace): The arguments

    Returns:
        result (tuple[int, object]): The exit code and what --json prints
    """
    args.exit_code = EXIT_OK

    try:
        if args.action is not run_doctor:
            assert_folder_structure()
        result = args.action(args)
        return args.exit_code, result
    except KeyboardInterrupt:
        exit_code, message = EXIT_INTERRUPTED, "Stopped."
    except CommandError as e:
        exit_code, message = e.exit_code, str(e)
    except (drafts.DraftNotFoundError, schedules.ScheduleNotFoundError) as e:
        exit_code, message = EXIT_NOT_FOUND, str(e)
    except ValueError as e:
        exit_code, message = EXIT_USAGE, str(e)
    except ConfigError as e:
        exit_code, message = EXIT_FAILED, str(e)
    except Exception as e:
        # A PipelineError, or something nobody thought of
        exit_code, message = EXIT_FAILED, str(e) or type(e).__name__

    error(message)
    return exit_code, {"error": message}


def main(arguments: list[str] | None = None) -> int:
    """
    Entry point of the command line.

    Args:
        arguments (list[str] | None): The arguments, by default those of the program

    Returns:
        exit_code (int): See the top of this file
    """
    args = build_parser().parse_args(arguments)

    if not args.json:
        return run_command(args)[0]

    # Everything that is printed on the way must not get between the JSON
    with contextlib.redirect_stdout(sys.stderr):
        exit_code, result = run_command(args)
    print(json.dumps(result, indent=2))

    return exit_code


if __name__ == "__main__":
    # Leaves through every "finally", so that no Firefox and no scheduled job is left behind
    for name in ("SIGTERM", "SIGHUP"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda number, _: sys.exit(128 + number))

    sys.exit(main())
