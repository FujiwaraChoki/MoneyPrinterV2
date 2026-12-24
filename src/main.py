import os
import signal
import subprocess
import sys

from datetime import datetime
from typing import Callable, List, Optional
from uuid import uuid4

from prettytable import PrettyTable
from termcolor import colored

import accounts
import chatgpt
import drafts
import pipeline
import scheduler
import schedules

from art import print_banner
from cache import (
    add_product,
    check_account,
    get_account,
    get_accounts,
    get_products,
    remove_account,
    remove_product,
)
from utils import rem_temp_files
from config import (
    ROOT_DIR,
    ConfigError,
    assert_folder_structure,
    get_first_time_running,
    get_llm_model,
    get_llm_provider,
    get_ollama_base_url,
    get_verbose,
)
from status import error, info, question, success, warning
from constants import (
    DRAFT_OPTIONS,
    OPTIONS,
    TWITTER_CRON_OPTIONS,
    TWITTER_OPTIONS,
    YOUTUBE_CRON_OPTIONS,
    YOUTUBE_OPTIONS,
)
from classes.Outreach import Outreach
from classes.AFM import AffiliateMarketing, is_valid_affiliate_link
from llm_provider import LLMError, find_model, get_active_model, list_models, select_model

# Times of day for the first entries of YOUTUBE_CRON_OPTIONS and TWITTER_CRON_OPTIONS.
# No time means the current one, so that the first run is in 24 hours.
CRON_TIMES = [
    [],
    ["10:00", "16:00"],
    ["08:00", "12:00", "18:00"],
]


def ask_yes_no(message: str) -> bool:
    """
    Asks a yes/no question. Everything except "y" and "yes" counts as no.

    Args:
        message (str): The question, without the answer hint

    Returns:
        answer (bool): True for yes
    """
    return question(f"{message} (Yes/No): ").strip().lower() in ("y", "yes")


def select_option(options: List[str], title: str = "OPTIONS", prompt: str = "Select an option: ") -> int:
    """
    Shows a numbered list and asks until a valid number is entered.

    Args:
        options (List[str]): The options to show
        title (str): Heading of the list
        prompt (str): The question to ask

    Returns:
        number (int): The chosen option, counted from 1
    """
    heading = f"============ {title} ============"
    info(f"\n{heading}", False)
    for number, option in enumerate(options, start=1):
        print(colored(f" {number}. {option}", "cyan"))
    info("=" * len(heading) + "\n", False)

    while True:
        user_input = question(prompt).strip()
        try:
            number = int(user_input)
        except ValueError:
            number = 0

        if 1 <= number <= len(options):
            return number

        warning(f"Please enter a number from 1 to {len(options)}.")


def pick_by_number(items: List[dict], user_input: str) -> Optional[dict]:
    """
    Finds the item a user picked from a table numbered from 1.

    Args:
        items (List[dict]): The items in the table
        user_input (str): What the user entered

    Returns:
        item (dict | None): The item, or None if there is no such number
    """
    for number, item in enumerate(items, start=1):
        if str(number) == user_input:
            return item

    return None


def shorten(text: str, max_length: int = 60) -> str:
    """
    Shortens text for display in a table.

    Args:
        text (str): The text
        max_length (int): The number of characters to keep

    Returns:
        text (str): The text, with "..." if something was cut off
    """
    return text if len(text) <= max_length else text[:max_length] + "..."


def attempt(description: str, action: Callable[[], None]) -> None:
    """
    Runs a menu action. A failure or Ctrl+C is reported and leads back to the
    menu instead of closing the app, which would also stop scheduled jobs.

    Args:
        description (str): What the action does, e.g. "Posting to Twitter"
        action (Callable): The action to run

    Returns:
        None
    """
    try:
        action()
    except KeyboardInterrupt:
        print()
        warning(f"{description} was cancelled.")
    except EOFError:
        raise
    except Exception as e:
        error(f"{description} failed: {str(e) or type(e).__name__}")


def ask_firefox_profile(provider: str) -> Optional[str]:
    """
    Asks for a Firefox profile folder and checks that it exists.

    Args:
        provider (str): "youtube" or "twitter"

    Returns:
        path (str | None): The path, empty for a YouTube account that only makes drafts.
            None if there is no such folder.
    """
    default_path = accounts.get_default_firefox_profile()
    is_optional = "firefox_profile" in accounts.OPTIONAL_FIELDS[provider]
    hint = ""
    if default_path:
        hint = f" (leave empty for {default_path})"
    elif is_optional:
        hint = " (only needed to publish, leave empty to add it later)"

    path = question(f" => Enter the path to the Firefox profile{hint}: ").strip()
    if not path and is_optional:
        return default_path

    try:
        return accounts.check_firefox_profile(path)
    except ValueError as e:
        error(f"{e} The account was not created.")
        return None


def ask_channel_id() -> str:
    """
    Asks for the optional YouTube channel ID.

    Returns:
        channel_id (str): The channel ID, empty for the default channel
    """
    info("If this Google account has several channels, enter the ID of the one to upload to.", False)

    while True:
        try:
            return accounts.parse_channel_id(
                question(" => Enter the channel ID (optional, starts with 'UC'): ")
            )
        except ValueError as e:
            warning(f"{e} Leave it empty to use the default channel.")


def ask_persona() -> str:
    """
    Asks for the optional voice and style of an account.

    Returns:
        persona (str): The description, can be empty
    """
    info("A description of the voice and style keeps everything this account publishes consistent.", False)
    return question(" => Enter the voice and style, e.g. 'dry humour, talks to beginners' (optional): ")


def save_account(provider: str, fields: dict) -> None:
    """
    Saves a new account.

    Args:
        provider (str): "youtube" or "twitter"
        fields (dict): What the user entered

    Returns:
        None
    """
    try:
        account = accounts.create_account(provider, fields)
    except ValueError as e:
        error(f"{e} The account was not created.")
        return

    success(f"Account configured successfully! Its UUID is {account['id']}")


def create_youtube_account() -> None:
    """
    Asks for the details of a new YouTube account and saves it.

    Returns:
        None
    """
    nickname = question(" => Enter a nickname for this account: ")
    fp_profile = ask_firefox_profile("youtube")
    if fp_profile is None:
        return

    save_account("youtube", {
        "nickname": nickname,
        "firefox_profile": fp_profile,
        "channel_id": ask_channel_id(),
        "niche": question(" => Enter the account niche: "),
        "language": question(" => Enter the account language (leave empty for English): ") or "English",
        "persona": ask_persona(),
    })


def create_twitter_account() -> None:
    """
    Asks for the details of a new Twitter account and saves it.

    Returns:
        None
    """
    nickname = question(" => Enter a nickname for this account: ")
    fp_profile = ask_firefox_profile("twitter")
    if fp_profile is None:
        return

    save_account("twitter", {
        "nickname": nickname,
        "firefox_profile": fp_profile,
        "topic": question(" => Enter the account topic: "),
        "persona": ask_persona(),
    })


def edit_account(provider: str, shown_accounts: List[dict]) -> None:
    """
    Asks which account to change and for its new details.

    Args:
        provider (str): "youtube" or "twitter"
        shown_accounts (List[dict]): The accounts, in the order they were shown

    Returns:
        None
    """
    account = pick_by_number(shown_accounts, question("Enter account number to edit: ").strip())
    if account is None:
        error("Invalid account selected. Please try again.")
        return

    info("Leave a line empty to keep the value, or enter '-' to remove an optional one.", False)
    labels = {"firefox_profile": "Firefox profile", "channel_id": "Channel ID", "persona": "Voice and style"}
    fields = {}
    for name in accounts.FIELDS[provider]:
        current = shorten(str(account.get(name) or "nothing"))
        value = question(f" => {labels.get(name, name.capitalize())} (now: {current}): ").strip()
        if value:
            fields[name] = "" if value == "-" and name in accounts.OPTIONAL_FIELDS[provider] else value

    try:
        accounts.edit_account(provider, account["id"], fields)
    except ValueError as e:
        error(f"{e} Nothing was changed.")
        return

    success("Account changed successfully!")


def delete_account(provider: str, shown_accounts: List[dict]) -> None:
    """
    Asks which account to delete and deletes it, together with its scheduled jobs.

    Args:
        provider (str): "youtube" or "twitter"
        shown_accounts (List[dict]): The accounts, in the order they were shown

    Returns:
        None
    """
    account = pick_by_number(shown_accounts, question("Enter account number to delete: ").strip())

    if account is None:
        error("Invalid account selected. Please try again.")
        return

    if not ask_yes_no(f"Are you sure you want to delete '{account.get('nickname', '')}'?"):
        warning("Account deletion canceled.", False)
        return

    had_schedules = bool(get_account_schedules(account["id"]))
    remove_account(provider, account["id"])
    if had_schedules:
        info("The scheduled jobs of this account were removed.")
    success("Account removed successfully!")


def choose_account(
    provider: str,
    detail_key: str,
    detail_label: str,
    create_account: Callable[[], None],
) -> Optional[dict]:
    """
    Shows the accounts of a provider and lets the user start, add or delete one.

    Args:
        provider (str): "youtube" or "twitter"
        detail_key (str): Account field shown in the last column
        detail_label (str): Heading of the last column
        create_account (Callable): Creates a new account interactively

    Returns:
        account (dict | None): The account to start, or None to return to the
            main menu
    """
    shown_accounts = get_accounts(provider)

    if len(shown_accounts) == 0:
        warning("No accounts found in cache.")
        if ask_yes_no("Create one now?"):
            create_account()
        return None

    table = PrettyTable()
    table.field_names = ["ID", "UUID", "Nickname", detail_label]
    for number, account in enumerate(shown_accounts, start=1):
        table.add_row([
            number,
            colored(account.get("id", ""), "cyan"),
            colored(account.get("nickname", ""), "blue"),
            colored(account.get(detail_key, ""), "green"),
        ])

    print(table)
    info("Type 'n' to add a new account, 'e' to edit or 'd' to delete one.", False)

    user_input = question("Select an account to start (or 'n' / 'e' / 'd'): ").strip().lower()

    if user_input == "n":
        create_account()
        return None

    if user_input == "e":
        edit_account(provider, shown_accounts)
        return None

    if user_input == "d":
        delete_account(provider, shown_accounts)
        return None

    account = pick_by_number(shown_accounts, user_input)
    if account is None:
        error("Invalid account selected. Please try again.")

    return account


def get_account_schedules(account_id: str) -> List[dict]:
    """
    Gets the scheduled jobs of an account.

    Args:
        account_id (str): The account UUID

    Returns:
        schedules (List[dict]): The schedules
    """
    return [
        schedule for schedule in schedules.list_schedules()
        if schedule["account_id"] == account_id
    ]


def ask_times() -> List[str]:
    """
    Asks for the times of day of a scheduled job.

    Returns:
        times (List[str]): The times, empty if nothing was entered
    """
    while True:
        user_input = question(" => Enter the times, e.g. 09:30, 18:00 (leave empty to cancel): ")
        if not user_input.strip():
            return []

        try:
            return schedules.clean_times([time.strip() for time in user_input.split(",")])
        except ValueError as e:
            warning(str(e))


def setup_cron_job(platform: str, account: dict, options: List[str], verb: str) -> None:
    """
    Asks how often to run an account and schedules it.

    Args:
        platform (str): "youtube" or "twitter"
        account (dict): The cached account
        options (List[str]): The frequencies to offer, followed by other times, removing
            the job and Quit
        verb (str): What the job does, e.g. "upload"

    Returns:
        None
    """
    existing = get_account_schedules(account["id"])
    for schedule in existing:
        state = "" if schedule["enabled"] else " (disabled)"
        result = f", last run: {schedule['last_status']}" if schedule["last_status"] else ""
        info(f"Current job: {schedule['mode']} at {', '.join(schedule['times'])}{state}{result}")

    info(f"How often do you want to {verb}?")
    choice = select_option(options)

    if choice == len(options):
        return

    if choice == len(options) - 1:
        for schedule in existing:
            schedules.remove_schedule(schedule["id"])
        success("Removed the CRON Job." if existing else "This account has no CRON Job.")
        return

    if choice <= len(CRON_TIMES):
        times = CRON_TIMES[choice - 1] or [datetime.now().strftime("%H:%M")]
    else:
        times = ask_times()
        if not times:
            return

    mode = "publish"
    if platform == "youtube" and not ask_yes_no(
        "Upload every video without asking you? Otherwise they wait in the drafts"
    ):
        mode = "draft"

    schedule = schedules.add_schedule(platform, account["id"], times, mode)
    for old_schedule in existing:
        schedules.remove_schedule(old_schedule["id"])

    next_run = schedules.get_next_run(schedule)
    success(f"Set up CRON Job. Next run: {next_run.strftime('%Y-%m-%d %H:%M')}")
    warning(
        "The job is saved, but it only runs while MPV2 is open: this app, the dashboard or "
        "'python src/cli.py schedule run'. Setting up another job for this account replaces "
        "this one."
    )


def publish_draft(draft_id: str) -> None:
    """
    Uploads a draft to YouTube and cross-posts it via Post Bridge.

    Args:
        draft_id (str): The draft ID

    Returns:
        None
    """
    info(" => Opening Firefox and uploading the video...")
    try:
        draft = pipeline.publish_draft(draft_id, interactive=True)
    except pipeline.PipelineError as e:
        error(f"Publishing failed: {e}")
        info("The video is still available in the drafts.")
        return

    success(f"Published '{draft['title']}' {draft['url']}")


def generate_and_upload_short(account: dict, topic: Optional[str] = None) -> None:
    """
    Generates a Short (optionally from a user-provided topic), then asks
    whether to upload it and cross-post it via Post Bridge. The video is kept
    as a draft either way.

    Args:
        account (dict): The YouTube account
        topic (str | None): Optional custom topic. When None, the topic is
            generated by the LLM from the account niche.

    Returns:
        None
    """
    info(
        f" => Generating a Short with {get_active_model()}. This can take several "
        "minutes, mostly for the script and the images (Ctrl+C to cancel)..."
    )
    draft = pipeline.create_short(account["id"], topic=topic)
    success(f"Saved the video to {drafts.draft_file(draft['id'], 'video')}")

    if ask_yes_no("Do you want to upload this video to YouTube?"):
        publish_draft(draft["id"])
    else:
        info("You can upload it later, it is in the drafts of the main menu.")


def show_videos(account_id: str) -> None:
    """
    Prints the uploaded videos of an account.

    Args:
        account_id (str): The account UUID

    Returns:
        None
    """
    videos = (get_account("youtube", account_id) or {}).get("videos") or []

    if len(videos) == 0:
        warning(" No videos found.")
        return

    table = PrettyTable()
    table.field_names = ["ID", "Date", "Title"]
    for number, video in enumerate(videos, start=1):
        table.add_row([
            number,
            colored(video["date"], "blue"),
            colored(shorten(video["title"]), "green"),
        ])

    print(table)


def show_posts(account_id: str) -> None:
    """
    Prints the posts of an account.

    Args:
        account_id (str): The account UUID

    Returns:
        None
    """
    posts = (get_account("twitter", account_id) or {}).get("posts") or []

    if len(posts) == 0:
        warning(" No posts found.")
        return

    table = PrettyTable()
    table.field_names = ["ID", "Date", "Content"]
    for number, post in enumerate(posts, start=1):
        table.add_row([
            number,
            colored(post["date"], "blue"),
            colored(shorten(post["content"]), "green"),
        ])

    print(table)


def post_to_twitter(account_id: str) -> None:
    """
    Generates and publishes a post.

    Args:
        account_id (str): The account UUID

    Returns:
        None
    """
    info(" => Writing a post and opening Firefox. This can take a minute...")
    pipeline.publish_tweet(account_id, pipeline.generate_tweet(account_id))


def youtube_menu() -> None:
    """
    Menu for the YouTube Shorts automation.

    Returns:
        None
    """
    info("Starting YT Shorts Automater...")

    account = choose_account("youtube", "niche", "Niche", create_youtube_account)
    if account is None:
        return
    check_account("youtube", account)

    while True:
        choice = select_option(YOUTUBE_OPTIONS)

        if choice == 1:
            attempt("Creating the Short", lambda: generate_and_upload_short(account))
        elif choice == 2:
            topic = question(" => Enter the topic / video idea for this Short: ").strip()

            if not topic:
                warning("No topic entered. Returning to the menu.")
                continue

            attempt("Creating the Short", lambda topic=topic: generate_and_upload_short(account, topic))
        elif choice == 3:
            attempt("Showing the Shorts", lambda: show_videos(account["id"]))
        elif choice == 4:
            attempt(
                "Setting up the CRON Job",
                lambda: setup_cron_job("youtube", account, YOUTUBE_CRON_OPTIONS, "upload"),
            )
        else:
            if get_verbose():
                info(" => Climbing Options Ladder...", False)
            return


def twitter_menu() -> None:
    """
    Menu for the Twitter bot.

    Returns:
        None
    """
    info("Starting Twitter Bot...")

    account = choose_account("twitter", "topic", "Account Topic", create_twitter_account)
    if account is None:
        return
    check_account("twitter", account)

    while True:
        choice = select_option(TWITTER_OPTIONS)

        if choice == 1:
            attempt("Posting to Twitter", lambda: post_to_twitter(account["id"]))
        elif choice == 2:
            attempt("Showing the posts", lambda: show_posts(account["id"]))
        elif choice == 3:
            attempt(
                "Setting up the CRON Job",
                lambda: setup_cron_job("twitter", account, TWITTER_CRON_OPTIONS, "post"),
            )
        else:
            if get_verbose():
                info(" => Climbing Options Ladder...", False)
            return


def create_product() -> Optional[dict]:
    """
    Asks for the details of a new affiliate product and saves it.

    Returns:
        product (dict | None): The product, or None if no link was entered or
            its Twitter account does not exist
    """
    while True:
        affiliate_link = question(" => Enter the affiliate link: ").strip()
        if not affiliate_link:
            warning("No link entered. The product was not saved.")
            return None
        if is_valid_affiliate_link(affiliate_link):
            break
        warning("That is not a full link. It has to start with https:// (leave it empty to cancel).")

    twitter_uuid = question(" => Enter the Twitter Account UUID: ").strip()

    if get_account("twitter", twitter_uuid) is None:
        error(
            f"There is no Twitter account with the UUID '{twitter_uuid}'. "
            "The Twitter Bot menu lists the UUIDs. The product was not saved."
        )
        return None

    product = {
        "id": str(uuid4()),
        "affiliate_link": affiliate_link,
        "twitter_uuid": twitter_uuid,
    }
    add_product(product)

    return product


def delete_product(products: List[dict]) -> None:
    """
    Asks which affiliate product to delete and deletes it.

    Args:
        products (List[dict]): The products, in the order they were shown

    Returns:
        None
    """
    product = pick_by_number(products, question("Enter product number to delete: ").strip())

    if product is None:
        error("Invalid product selected. Please try again.")
        return

    if not ask_yes_no(f"Are you sure you want to delete {product['affiliate_link']}?"):
        warning("Product deletion canceled.", False)
        return

    remove_product(product["id"])
    success("Product removed successfully!")


def choose_product() -> Optional[dict]:
    """
    Shows the affiliate products and lets the user start, add or delete one.

    Returns:
        product (dict | None): The product to promote, or None to return to
            the main menu
    """
    products = get_products()

    if len(products) == 0:
        warning("No products found in cache.")
        return create_product() if ask_yes_no("Create one now?") else None

    table = PrettyTable()
    table.field_names = ["ID", "Affiliate Link", "Twitter Account UUID"]
    for number, product in enumerate(products, start=1):
        table.add_row([
            number,
            colored(product["affiliate_link"], "cyan"),
            colored(product["twitter_uuid"], "blue"),
        ])

    print(table)
    info("Type 'n' to add a new product or 'd' to delete one.", False)

    user_input = question("Select a product to start (or 'n' / 'd'): ").strip().lower()

    if user_input == "n":
        return create_product()

    if user_input == "d":
        delete_product(products)
        return None

    product = pick_by_number(products, user_input)
    if product is None:
        error("Invalid product selected. Please try again.")

    return product


def promote_product(product: dict) -> None:
    """
    Generates a pitch for a product and shares it on Twitter.

    Args:
        product (dict): The cached product

    Returns:
        None
    """
    account = get_account("twitter", product["twitter_uuid"])

    if account is None:
        error(
            f"The Twitter account of this product ({product['twitter_uuid']}) no longer exists. "
            "Add the product again with another account."
        )
        return
    check_account("twitter", account)

    with scheduler.exclusive_work():
        info(" => Opening the product page in Firefox and writing a pitch...")
        afm = AffiliateMarketing(
            product["affiliate_link"],
            account["firefox_profile"],
            account["id"],
            account["nickname"],
            account["topic"],
        )
        try:
            afm.generate_pitch()
            afm.share_pitch("twitter")
        finally:
            afm.quit()


def affiliate_menu() -> None:
    """
    Menu for affiliate marketing.

    Returns:
        None
    """
    info("Starting Affiliate Marketing...")

    product = choose_product()
    if product is not None:
        attempt("Promoting the product", lambda: promote_product(product))


def outreach_menu() -> None:
    """
    Runs the local business outreach.

    Returns:
        None
    """
    info("Starting Outreach...")

    def run_outreach() -> None:
        with scheduler.exclusive_work():
            Outreach().start()

    attempt("Outreach", run_outreach)


def show_draft(draft: dict) -> None:
    """
    Prints everything about a draft.

    Args:
        draft (dict): The draft

    Returns:
        None
    """
    for name in ("status", "error", "url", "account_nickname", "created", "topic", "title"):
        if draft[name]:
            print(f"{colored(name.replace('_', ' ').capitalize(), 'cyan')}: {draft[name]}")
    print(f"{colored('Tags', 'cyan')}: {', '.join(draft['tags'])}")
    print(f"{colored('Description', 'cyan')}:\n{draft['description']}")
    print(f"{colored('Script', 'cyan')}:\n{draft['script']}")
    print(f"{colored('Video', 'cyan')}: {drafts.draft_file(draft['id'], 'video')}")


def edit_draft(draft: dict) -> None:
    """
    Asks for a new title and description of a draft.

    Args:
        draft (dict): The draft

    Returns:
        None
    """
    drafts.check_editable(draft)
    info("Leave a line empty to keep the value.", False)
    entered = {
        "title": question(f" => Title (now: {draft['title']}): ").strip(),
        "description": question(" => Description, \\n for a new line: ").strip().replace("\\n", "\n"),
    }
    drafts.edit_draft(draft["id"], **{name: text for name, text in entered.items() if text})
    success("Draft changed successfully!")


def drafts_menu() -> None:
    """
    Menu for the generated videos: show, publish, edit and delete them.

    Returns:
        None
    """
    scheduler.recover_drafts()

    shown_drafts = drafts.list_drafts()
    if not shown_drafts:
        warning("There are no drafts. Generate a Short first.")
        return

    table = PrettyTable()
    table.field_names = ["ID", "Created", "Account", "Status", "Title"]
    for number, draft in enumerate(shown_drafts, start=1):
        table.add_row([
            number,
            colored(draft["created"][:16].replace("T", " "), "blue"),
            colored(draft["account_nickname"], "cyan"),
            draft["status"],
            colored(shorten(draft["title"]), "green"),
        ])
    print(table)

    draft = pick_by_number(shown_drafts, question("Select a draft: ").strip())
    if draft is None:
        error("Invalid draft selected. Please try again.")
        return

    while True:
        choice = select_option(DRAFT_OPTIONS)
        draft = drafts.get_draft(draft["id"])
        if draft is None:
            warning("This draft was deleted.")
            return

        if choice == 1:
            attempt("Showing the draft", lambda draft=draft: show_draft(draft))
        elif choice == 2:
            if draft["status"] == "failed" and draft["error"]:
                warning(f"The last try failed: {draft['error']}")
            if ask_yes_no(f"Upload '{draft['title']}' to YouTube?"):
                attempt("Publishing", lambda draft=draft: publish_draft(draft["id"]))
                return
        elif choice == 3:
            attempt("Changing the draft", lambda draft=draft: edit_draft(draft))
        elif choice == 4:
            if ask_yes_no("Delete this draft and its video?"):
                drafts.delete_draft(draft["id"])
                success("Draft deleted successfully!")
                return
        else:
            return


def dashboard_menu() -> None:
    """
    Runs the dashboard until Ctrl+C, then returns to the menu.

    Returns:
        None
    """
    # Slow to import, and not needed for the menu
    from web import run_dashboard

    info("Press Ctrl+C to close the dashboard and return to the menu.")
    try:
        attempt("The dashboard", run_dashboard)
    finally:
        # The dashboard stops it when it closes
        scheduler.start()


def main_menu() -> None:
    """
    Shows the main menu until the user quits. Users can:
    1. Start the YouTube Shorts Automater to manage YouTube accounts,
       generate and upload videos, and set up CRON jobs.
    2. Start a Twitter Bot to manage Twitter accounts, post tweets, and
       schedule posts using CRON jobs.
    3. Manage Affiliate Marketing by creating pitches and sharing them via
       Twitter accounts.
    4. Initiate an Outreach process for engagement and promotion tasks.
    5. Review, edit, publish and delete generated videos.
    6. Open the dashboard in the browser.
    7. Exit the application.

    Returns:
        None
    """
    menus = [youtube_menu, twitter_menu, affiliate_menu, outreach_menu, drafts_menu, dashboard_menu]

    while True:
        choice = select_option(OPTIONS)

        if choice == len(OPTIONS):
            if get_verbose():
                print(colored(" => Quitting...", "blue"))
            return

        try:
            menus[choice - 1]()
        except EOFError:
            raise
        except Exception as e:
            # Nothing runs the scheduled jobs while the app is closed.
            error(f"{OPTIONS[choice - 1]} stopped: {str(e) or type(e).__name__}")


def choose_chatgpt_model() -> None:
    """
    Signs in with ChatGPT if needed, and shows the model that is used.

    Returns:
        None
    """
    if chatgpt.get_problem():
        info(" => ChatGPT is selected, but you are not signed in yet.")
        # A process of its own, because it waits for the browser and the keyboard at once
        command = [sys.executable, os.path.join(ROOT_DIR, "src", "cli.py"), "chatgpt", "login"]
        if subprocess.run(command, check=False).returncode != 0:
            error("Without ChatGPT, choose another llm_provider in config.json.")
            sys.exit(1)

    try:
        success(f"Using ChatGPT with the model {find_model()}")
    except LLMError as e:
        # The rest of the menu works without it, and the problem may be gone in a minute
        warning(str(e))


def choose_model() -> None:
    """
    Selects the language model: the configured one, or else one the user picks.

    Returns:
        None
    """
    provider = get_llm_provider()
    if provider == "chatgpt":
        choose_chatgpt_model()
        return

    configured_model = get_llm_model()
    if configured_model:
        # Not selected, so that a change of the settings in the dashboard has an effect
        success(f"Using configured model: {configured_model}")
        return

    server = f"Ollama at {get_ollama_base_url()}" if provider == "ollama" else provider
    info(f" => Looking for models on {server}...")
    try:
        models = list_models()
    except Exception as e:
        error(f"Could not get the models of {server}: {e}")
        info("You can also use your ChatGPT plan: python src/cli.py chatgpt login", False)
        sys.exit(1)

    if not models:
        hint = " Pull a model first (e.g. 'ollama pull llama3.2:3b')." if provider == "ollama" else ""
        error(f"No models found on {server}.{hint}")
        sys.exit(1)

    # Nothing to choose from, see also llm_provider.find_model()
    number = 1 if len(models) == 1 else select_option(models, "MODELS", "Select a model: ")
    model = models[number - 1]
    select_model(model)
    success(f"Using model: {model}")


def start_scheduler() -> None:
    """
    Starts running the scheduled jobs and tells the user about them.

    Returns:
        None
    """
    count = sum(schedule["enabled"] for schedule in schedules.list_schedules())
    if count > 0:
        if scheduler.is_runner_open():
            info(f"{count} scheduled job(s) are run by another open MPV2 at the moment.")
        else:
            info(f"{count} scheduled job(s) run while this app is open.")

    scheduler.start()


def main() -> None:
    """
    Main entry point: prepares the app and shows the main menu.

    Returns:
        None
    """
    # Closing the terminal must not leave a scheduled job behind that nobody can stop.
    for name in ("SIGTERM", "SIGHUP"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda number, _: sys.exit(128 + number))

    print_banner()

    if get_first_time_running():
        print(colored("Hey! It looks like you're running MoneyPrinter V2 for the first time. Let's get you setup first!", "yellow"))

    try:
        # Setup file tree
        assert_folder_structure()

        # Remove temporary files
        rem_temp_files()

        choose_model()
        scheduler.recover_drafts()
        start_scheduler()

        try:
            main_menu()
        except EOFError:
            # The terminal or pipe was closed, so nobody can answer anymore.
            pass

        scheduler.shutdown()
    except EOFError:
        # Closed before a model was selected
        pass
    except KeyboardInterrupt:
        print()
        print(colored(" => Quitting...", "blue"))
    except ConfigError as e:
        error(str(e))
        sys.exit(1)
    finally:
        # Only finds a running job if shutdown() did not wait for it.
        scheduler.abort()


if __name__ == "__main__":
    main()
