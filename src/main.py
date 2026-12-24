import os
import re
import signal
import sys

from uuid import uuid4
from typing import Callable, List, Optional
from termcolor import colored
from prettytable import PrettyTable

import scheduler

from art import print_banner
from cache import (
    add_account,
    add_product,
    check_account,
    get_account,
    get_accounts,
    get_products,
    remove_account,
)
from utils import fetch_songs, rem_temp_files
from config import (
    ConfigError,
    assert_folder_structure,
    get_first_time_running,
    get_firefox_profile_path,
    get_ollama_base_url,
    get_ollama_model,
    get_verbose,
)
from output import save_video
from status import error, info, question, success, warning
from constants import (
    OPTIONS,
    TWITTER_CRON_OPTIONS,
    TWITTER_OPTIONS,
    YOUTUBE_CRON_OPTIONS,
    YOUTUBE_OPTIONS,
)
from classes.Tts import TTS
from classes.Twitter import Twitter
from classes.YouTube import YouTube
from classes.Outreach import Outreach
from classes.AFM import AffiliateMarketing, is_valid_affiliate_link
from llm_provider import get_active_model, list_models, select_model
from post_bridge_integration import maybe_crosspost_youtube_short

# Times of day for each entry of YOUTUBE_CRON_OPTIONS and TWITTER_CRON_OPTIONS,
# except the last one (Quit). No time means every 24 hours, counted from now.
CRON_TIMES = [
    [],
    ["10:00", "16:00"],
    ["08:00", "12:00", "18:00"],
]

_tts: Optional[TTS] = None


def get_tts() -> TTS:
    """
    Creates the text-to-speech instance on first use and keeps it, so that the
    model is loaded only once for all videos of a session.

    Returns:
        tts (TTS): The TTS instance
    """
    global _tts

    if _tts is None:
        _tts = TTS()

    return _tts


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


def ask_firefox_profile() -> Optional[str]:
    """
    Asks for a Firefox profile folder and checks that it exists, since a wrong
    path would otherwise only show up after a whole video was generated.

    Returns:
        path (str | None): The path, or None if there is no such folder
    """
    default_path = get_firefox_profile_path()
    hint = f" (leave empty for {default_path})" if default_path else ""
    user_input = question(f" => Enter the path to the Firefox profile{hint}: ")
    path = os.path.expanduser(user_input.strip().strip("\"'")) or default_path

    if not path or not os.path.isdir(path):
        error(f"There is no Firefox profile folder at '{path}'. The account was not created.")
        return None

    return path


def ask_channel_id() -> Optional[str]:
    """
    Asks for the optional YouTube channel ID.

    Returns:
        channel_id (str | None): The channel ID, or None for the default channel
    """
    info("If this Google account has several channels, enter the ID of the one to upload to.", False)

    while True:
        user_input = question(" => Enter the channel ID (optional, starts with 'UC'): ").strip()
        if not user_input:
            return None

        # Also accepts a pasted channel or YouTube Studio URL.
        match = re.search(r"(?<![\w-])UC[\w-]{22}(?![\w-])", user_input)
        if match:
            return match.group(0)

        warning("That is not a channel ID. Leave it empty to use the default channel.")


def create_youtube_account() -> None:
    """
    Asks for the details of a new YouTube account and saves it.

    Returns:
        None
    """
    generated_uuid = str(uuid4())
    success(f" => Generated ID: {generated_uuid}")

    nickname = question(" => Enter a nickname for this account: ")
    fp_profile = ask_firefox_profile()
    if fp_profile is None:
        return
    channel_id = ask_channel_id()
    niche = question(" => Enter the account niche: ")
    language = question(" => Enter the account language: ")

    account = {
        "id": generated_uuid,
        "nickname": nickname,
        "firefox_profile": fp_profile,
        "niche": niche,
        "language": language,
        "videos": [],
    }
    if channel_id:
        account["channel_id"] = channel_id

    add_account("youtube", account)
    success("Account configured successfully!")


def create_twitter_account() -> None:
    """
    Asks for the details of a new Twitter account and saves it.

    Returns:
        None
    """
    generated_uuid = str(uuid4())
    success(f" => Generated ID: {generated_uuid}")

    nickname = question(" => Enter a nickname for this account: ")
    fp_profile = ask_firefox_profile()
    if fp_profile is None:
        return
    topic = question(" => Enter the account topic: ")

    add_account("twitter", {
        "id": generated_uuid,
        "nickname": nickname,
        "firefox_profile": fp_profile,
        "topic": topic,
        "posts": [],
    })
    success("Account configured successfully!")


def delete_account(provider: str, accounts: List[dict]) -> None:
    """
    Asks which account to delete and deletes it, together with its scheduled jobs.

    Args:
        provider (str): "youtube" or "twitter"
        accounts (List[dict]): The accounts, in the order they were shown

    Returns:
        None
    """
    account = pick_by_number(accounts, question("Enter account number to delete: ").strip())

    if account is None:
        error("Invalid account selected. Please try again.")
        return

    if not ask_yes_no(f"Are you sure you want to delete '{account.get('nickname', '')}'?"):
        warning("Account deletion canceled.", False)
        return

    remove_account(provider, account["id"])
    if scheduler.cancel_account(account["id"]) > 0:
        info("The scheduled jobs of this account were cancelled.")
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
    accounts = get_accounts(provider)

    if len(accounts) == 0:
        warning("No accounts found in cache.")
        if ask_yes_no("Create one now?"):
            create_account()
        return None

    table = PrettyTable()
    table.field_names = ["ID", "UUID", "Nickname", detail_label]
    for number, account in enumerate(accounts, start=1):
        table.add_row([
            number,
            colored(account.get("id", ""), "cyan"),
            colored(account.get("nickname", ""), "blue"),
            colored(account.get(detail_key, ""), "green"),
        ])

    print(table)
    info("Type 'n' to add a new account or 'd' to delete one.", False)

    user_input = question("Select an account to start (or 'n' / 'd'): ").strip().lower()

    if user_input == "n":
        create_account()
        return None

    if user_input == "d":
        delete_account(provider, accounts)
        return None

    account = pick_by_number(accounts, user_input)
    if account is None:
        error("Invalid account selected. Please try again.")

    return account


def setup_cron_job(platform: str, account: dict, options: List[str], verb: str) -> None:
    """
    Asks how often to run an account and schedules it.

    Args:
        platform (str): "youtube" or "twitter"
        account (dict): The cached account
        options (List[str]): The frequencies to offer, the last one being Quit
        verb (str): What the job does, e.g. "upload"

    Returns:
        None
    """
    info(f"How often do you want to {verb}?")
    choice = select_option(options)

    if choice == len(options):
        return

    next_run = scheduler.schedule_account(
        platform, account, CRON_TIMES[choice - 1], get_active_model()
    )
    success(f"Set up CRON Job. Next run: {next_run.strftime('%Y-%m-%d %H:%M')}")
    warning(
        "Jobs only run while this app is open, and are gone once you quit. "
        "Setting up another job for this account replaces this one."
    )


def generate_and_upload_short(youtube: YouTube, topic: Optional[str] = None) -> None:
    """
    Generates a Short (optionally from a user-provided topic), then asks
    whether to upload it and cross-post it via Post Bridge. The video is kept
    in the output folder either way.

    Args:
        youtube (YouTube): The YouTube automation instance.
        topic (str | None): Optional custom topic. When None, the topic is
            generated by the LLM from the account niche.

    Returns:
        None
    """
    with scheduler.exclusive_work():
        rem_temp_files()
        tts = get_tts()

        info(
            f" => Generating a Short with {get_active_model()}. This can take several "
            "minutes, mostly for the script and the images (Ctrl+C to cancel)..."
        )
        video_path = youtube.generate_video(tts, topic=topic)

        title = youtube.metadata.get("title", "")
        # Moved right away, so that it is kept whatever happens during the question below.
        youtube.video_path = save_video(video_path, title)

    success(f"Saved the video to {youtube.video_path}")

    if not ask_yes_no("Do you want to upload this video to YouTube?"):
        return

    with scheduler.exclusive_work():
        info(" => Opening Firefox and uploading the video...")
        try:
            uploaded = youtube.upload_video()
        finally:
            youtube.quit()

    if uploaded:
        maybe_crosspost_youtube_short(
            video_path=youtube.video_path,
            title=title,
            interactive=True,
        )
    else:
        warning("YouTube upload failed. Skipping Post Bridge cross-post.")
        info(f"The video is still available at {youtube.video_path}")


def show_videos(youtube: YouTube) -> None:
    """
    Prints the uploaded videos of an account.

    Args:
        youtube (YouTube): The YouTube automation instance

    Returns:
        None
    """
    videos = youtube.get_videos()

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


def show_posts(twitter: Twitter) -> None:
    """
    Prints the posts of an account.

    Args:
        twitter (Twitter): The Twitter bot

    Returns:
        None
    """
    posts = twitter.get_posts()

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


def post_to_twitter(twitter: Twitter) -> None:
    """
    Generates and publishes a post.

    Args:
        twitter (Twitter): The Twitter bot

    Returns:
        None
    """
    with scheduler.exclusive_work():
        info(" => Writing a post and opening Firefox. This can take a minute...")
        try:
            twitter.post()
        finally:
            twitter.quit()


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

    youtube = YouTube(
        account["id"],
        account["nickname"],
        account["firefox_profile"],
        account["niche"],
        account["language"],
        channel_id=account.get("channel_id"),
    )

    while True:
        choice = select_option(YOUTUBE_OPTIONS)

        if choice == 1:
            attempt("Creating the Short", lambda: generate_and_upload_short(youtube))
        elif choice == 2:
            topic = question(" => Enter the topic / video idea for this Short: ").strip()

            if not topic:
                warning("No topic entered. Returning to the menu.")
                continue

            attempt("Creating the Short", lambda: generate_and_upload_short(youtube, topic=topic))
        elif choice == 3:
            attempt("Showing the Shorts", lambda: show_videos(youtube))
        elif choice == 4:
            setup_cron_job("youtube", account, YOUTUBE_CRON_OPTIONS, "upload")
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

    twitter = Twitter(
        account["id"],
        account["nickname"],
        account["firefox_profile"],
        account["topic"],
    )

    while True:
        choice = select_option(TWITTER_OPTIONS)

        if choice == 1:
            attempt("Posting to Twitter", lambda: post_to_twitter(twitter))
        elif choice == 2:
            attempt("Showing the posts", lambda: show_posts(twitter))
        elif choice == 3:
            setup_cron_job("twitter", account, TWITTER_CRON_OPTIONS, "post")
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


def choose_product() -> Optional[dict]:
    """
    Shows the affiliate products and lets the user start or add one.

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
    info("Type 'n' to add a new product.", False)

    user_input = question("Select a product to start (or 'n'): ").strip().lower()

    if user_input == "n":
        return create_product()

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
    5. Exit the application.

    Returns:
        None
    """
    menus = [youtube_menu, twitter_menu, affiliate_menu, outreach_menu]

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
            # Closing the app would also stop all scheduled jobs.
            error(f"{OPTIONS[choice - 1]} stopped: {str(e) or type(e).__name__}")


def choose_model() -> None:
    """
    Selects the Ollama model: the configured one, or else one the user picks.

    Returns:
        None
    """
    configured_model = get_ollama_model()
    if configured_model:
        select_model(configured_model)
        success(f"Using configured model: {configured_model}")
        return

    info(f" => Looking for models on Ollama at {get_ollama_base_url()}...")
    try:
        models = list_models()
    except Exception as e:
        error(f"Could not connect to Ollama: {e}")
        sys.exit(1)

    if not models:
        error("No models found on Ollama. Pull a model first (e.g. 'ollama pull llama3.2:3b').")
        sys.exit(1)

    model = models[select_option(models, "OLLAMA MODELS", "Select a model: ") - 1]
    select_model(model)
    success(f"Using model: {model}")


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

        # Fetch MP3 Files
        fetch_songs()

        choose_model()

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
