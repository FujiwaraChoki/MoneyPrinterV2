"""
The accounts as the dashboard shows and edits them.

A Firefox profile is a folder. The page never sends its path: it picks one of the profiles
that were found on this computer, by an ID.
"""
import configparser
import hashlib
import os

import accounts

from accounts import PLATFORMS, get_optional_fields
from cache import check_account, get_account, get_accounts, remove_account
from config import ConfigError, get_firefox_profile_path, is_hosted

# What an account stores about its content is called differently on each platform
SUBJECT_FIELDS = {"youtube": "niche", "twitter": "topic"}


def _firefox_dirs() -> list[str]:
    """
    Gets the directories in which Firefox keeps its profiles.ini.

    Returns:
        dirs (list[str]): The directories for Windows, macOS and Linux
    """
    home = os.path.expanduser("~")
    config_home = os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
    dirs = [
        os.path.join(home, "Library", "Application Support", "Firefox"),
        os.path.join(home, ".mozilla", "firefox"),
        os.path.join(config_home, "mozilla", "firefox"),
        os.path.join(home, "snap", "firefox", "common", ".mozilla", "firefox"),
    ]
    if os.environ.get("APPDATA"):
        dirs.insert(0, os.path.join(os.environ["APPDATA"], "Mozilla", "Firefox"))

    return dirs


def get_profile_id(path: str) -> str:
    """
    Gets the ID the page uses for a profile.

    Args:
        path (str): The path to the profile

    Returns:
        profile_id (str): The ID
    """
    return hashlib.sha256(os.path.normpath(path).encode("utf-8", "replace")).hexdigest()[:16]


def normalize_path(path: object) -> str:
    """
    Cleans up a stored profile path.

    Args:
        path (object): The path as written in a file

    Returns:
        path (str): The absolute path, empty if there is none
    """
    cleaned = str(path or "").strip().strip("\"'")
    return os.path.abspath(os.path.expanduser(cleaned)) if cleaned else ""


def list_profiles() -> list[dict]:
    """
    Finds the Firefox profiles on this computer: the ones Firefox knows, the one from
    config.json and those that are used by an account already.

    Returns:
        profiles (list[dict]): {"id", "name", "path"} for each profile that exists
    """
    if is_hosted():
        return []

    found: dict[str, str] = {}

    try:
        configured = normalize_path(get_firefox_profile_path())
    except ConfigError:
        configured = ""
    if configured:
        found[configured] = f"{os.path.basename(configured)} (default in Settings)"

    for firefox_dir in _firefox_dirs():
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            parser.read(os.path.join(firefox_dir, "profiles.ini"), encoding="utf-8-sig")
        except (configparser.Error, UnicodeDecodeError, OSError):
            continue
        for name in parser.sections():
            if name.startswith("Profile") and parser[name].get("Path"):
                # An absolute path stays as it is
                path = os.path.normpath(os.path.join(firefox_dir, parser[name]["Path"]))
                found.setdefault(path, parser[name].get("Name") or os.path.basename(path))

    for platform in PLATFORMS:
        for account in get_accounts(platform):
            path = normalize_path(account.get("firefox_profile"))
            if path:
                found.setdefault(path, os.path.basename(path))

    return [
        {"id": get_profile_id(path), "name": name, "path": path}
        for path, name in found.items()
        if os.path.isdir(path)
    ]


def find_profile(profile_id: str) -> str:
    """
    Gets the path of a profile that was offered to the page.

    Args:
        profile_id (str): The ID of the profile

    Returns:
        path (str): The path

    Raises:
        ValueError: If there is no such profile
    """
    for profile in list_profiles():
        if profile["id"] == profile_id:
            return profile["path"]

    raise ValueError("That Firefox profile no longer exists. Pick another one.")


def describe_account(platform: str, account: dict) -> dict:
    """
    Gets what the page shows about an account.

    Args:
        platform (str): "youtube" or "twitter"
        account (dict): The stored account

    Returns:
        account (dict): The account with the same field names for both platforms
    """
    problem = ""
    try:
        check_account(platform, account)
    except ValueError:
        problem = "Some details of this account are missing. Edit it to fill them in."

    profile = normalize_path(account.get("firefox_profile"))
    publish_problem = ""
    if not problem and not is_hosted() and not os.path.isdir(profile):
        text = "no longer exists. Pick another one" if profile else "is missing. Pick one"
        text = f"The Firefox profile of this account {text}"
        if "firefox_profile" in get_optional_fields(platform):
            publish_problem = f"{text} to publish. Drafts work without it."
        else:
            problem = f"{text}."

    return {
        "id": account.get("id") or "",
        "platform": platform,
        "nickname": account.get("nickname") or "",
        "subject": account.get(SUBJECT_FIELDS[platform]) or "",
        "language": account.get("language") or "",
        "persona": account.get("persona") or "",
        "channel_id": account.get("channel_id") or "",
        "profile_id": get_profile_id(profile) if profile else "",
        "profile_name": os.path.basename(profile),
        "published": len(account.get("videos" if platform == "youtube" else "posts") or []),
        # Why it cannot be used at all, or only not to publish
        "problem": problem,
        "publish_problem": publish_problem,
    }


def list_accounts() -> list[dict]:
    """
    Gets the accounts of all platforms.

    Returns:
        accounts (list[dict]): The accounts, see describe_account()
    """
    return [
        describe_account(platform, account)
        # The hosted version only makes Shorts
        for platform in (("youtube",) if is_hosted() else PLATFORMS)
        for account in get_accounts(platform)
    ]


def _to_fields(platform: str, values: dict) -> dict:
    """
    Turns the values of the account form into account fields.

    Args:
        platform (str): "youtube" or "twitter"
        values (dict): The entered values. Missing ones are left out of the result.

    Returns:
        fields (dict): The fields for the accounts module

    Raises:
        ValueError: If something was not filled in correctly
    """
    subject_label = "What the channel is about" if platform == "youtube" else "What the account posts about"
    # Label and maximum length. The channel ID may be a whole URL.
    texts = {
        "nickname": ("The name", 60),
        "subject": (subject_label, 500),
        "persona": ("The voice and style", 2000),
    }
    if platform == "youtube":
        texts |= {"language": ("The language", 60), "channel_id": ("The channel ID", 300)}

    fields = {}
    for name, (label, limit) in texts.items():
        if name not in values:
            continue
        text = str(values[name] or "").strip()
        if not text and name not in get_optional_fields(platform):
            raise ValueError(f"{label} is missing.")
        if len(text) > limit:
            raise ValueError(f"{label} is too long, it can have up to {limit} characters.")
        fields[SUBJECT_FIELDS[platform] if name == "subject" else name] = text

    if "profile_id" in values:
        profile_id = str(values["profile_id"] or "")
        if not profile_id and "firefox_profile" not in get_optional_fields(platform):
            raise ValueError("Pick the Firefox profile that is logged in to this account.")
        fields["firefox_profile"] = find_profile(profile_id) if profile_id else ""

    return fields


def create_account(platform: str, values: dict) -> dict:
    """
    Creates an account.

    Args:
        platform (str): "youtube" or "twitter"
        values (dict): The values of the form

    Returns:
        account (dict): The new account, see describe_account()

    Raises:
        ValueError: If something was not filled in correctly
    """
    required = {"nickname": "", "subject": "", "profile_id": ""}
    account = accounts.create_account(platform, _to_fields(platform, {**required, **values}))
    return describe_account(platform, account)


def edit_account(platform: str, account_id: str, values: dict) -> dict:
    """
    Changes an account.

    Args:
        platform (str): "youtube" or "twitter"
        account_id (str): The ID of the account
        values (dict): The values to change

    Returns:
        account (dict): The changed account, see describe_account()

    Raises:
        KeyError: If the account does not exist
        ValueError: If something was not filled in correctly
    """
    account = accounts.edit_account(platform, account_id, _to_fields(platform, values))
    return describe_account(platform, account)


def delete_account(platform: str, account_id: str) -> None:
    """
    Removes an account.

    Args:
        platform (str): "youtube" or "twitter"
        account_id (str): The ID of the account

    Returns:
        None

    Raises:
        KeyError: If the account does not exist
    """
    if get_account(platform, account_id) is None:
        raise KeyError(account_id)

    remove_account(platform, account_id)
