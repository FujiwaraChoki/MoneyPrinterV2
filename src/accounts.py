"""
Creates and changes accounts for the menu and the command line.
"""
import os
import re

from uuid import uuid4

from cache import add_account, get_account, get_accounts, update_account
from config import get_firefox_profile_path, is_hosted

PLATFORMS = ("youtube", "twitter")

# Which fields can be set, and which of them may be empty
FIELDS = {
    "youtube": ("nickname", "firefox_profile", "niche", "language", "channel_id", "persona"),
    "twitter": ("nickname", "firefox_profile", "topic", "persona"),
}
OPTIONAL_FIELDS = {
    # Firefox is only needed to publish, not to create drafts
    "youtube": ("firefox_profile", "channel_id", "persona"),
    "twitter": ("persona",),
}


def _clean_path(path: str) -> str:
    """
    Cleans a path that was entered or pasted.

    Args:
        path (str): The path, maybe with quotes or "~"

    Returns:
        path (str): The path, empty if there is none
    """
    return os.path.expanduser(path.strip().strip("\"'"))


def get_optional_fields(platform: str) -> tuple[str, ...]:
    """
    Gets the fields an account may leave empty.

    Args:
        platform (str): "youtube" or "twitter"

    Returns:
        names (tuple[str, ...]): The names. The hosted version has no Firefox and never
            needs a profile.
    """
    names = OPTIONAL_FIELDS[platform]
    return (*names, "firefox_profile") if is_hosted() else names


def get_default_firefox_profile() -> str:
    """
    Gets the profile that new accounts use.

    Returns:
        path (str): The folder from config.json, empty if it is not set or does not exist
    """
    path = _clean_path(get_firefox_profile_path())
    return path if os.path.isdir(path) else ""


def check_firefox_access(account: dict) -> None:
    """
    Checks that an account can publish. YouTube accounts without a Firefox profile can only
    create drafts.

    Args:
        account (dict): The account

    Returns:
        None

    Raises:
        ValueError: If the account has no profile or its folder does not exist
    """
    path = _clean_path(account.get("firefox_profile") or "")
    if path and os.path.isdir(path):
        return

    problem = f"does not exist anymore: {path}" if path else "is missing"
    raise ValueError(
        f"The Firefox profile of '{account.get('nickname') or account.get('id')}' {problem}. "
        "It is needed to publish. Create one in Firefox under about:profiles, log in to the "
        "account there, close Firefox and choose the profile in the account."
    )


def check_firefox_profile(path: str) -> str:
    """
    Checks that a Firefox profile exists, since a wrong path would otherwise only show up
    after a whole video was generated.

    Args:
        path (str): The folder, empty for the one in config.json

    Returns:
        path (str): The cleaned path

    Raises:
        ValueError: If there is no such folder
    """
    path = _clean_path(path) or _clean_path(get_firefox_profile_path())
    if not path or not os.path.isdir(path):
        raise ValueError(f"There is no Firefox profile folder at '{path}'.")

    return path


def parse_channel_id(text: str) -> str:
    """
    Finds the channel ID in what the user entered.

    Args:
        text (str): A channel ID, or the URL of a channel or of YouTube Studio

    Returns:
        channel_id (str): The channel ID, empty if nothing was entered

    Raises:
        ValueError: If it contains no channel ID
    """
    if not text.strip():
        return ""

    match = re.search(r"(?<![\w-])UC[\w-]{22}(?![\w-])", text)
    if not match:
        raise ValueError("That is not a channel ID. It starts with 'UC' and has 24 characters.")

    return match.group(0)


def _clean_fields(platform: str, fields: dict) -> dict:
    """
    Checks the fields of an account.

    Args:
        platform (str): "youtube" or "twitter"
        fields (dict): The entered values

    Returns:
        fields (dict): The cleaned values

    Raises:
        ValueError: If a field does not exist or its value is not usable
    """
    if platform not in PLATFORMS:
        raise ValueError(f"Unknown platform '{platform}'. Use: {', '.join(PLATFORMS)}.")

    cleaned = {}
    for name, value in fields.items():
        if name not in FIELDS[platform]:
            raise ValueError(f"A {platform} account has no {name.replace('_', ' ')}.")

        value = value.strip()
        is_optional = name in get_optional_fields(platform)
        if name == "firefox_profile" and (value or not is_optional):
            value = check_firefox_profile(value)
        elif name == "channel_id":
            value = parse_channel_id(value)

        if not value and not is_optional:
            raise ValueError(f"The {name.replace('_', ' ')} cannot be empty.")
        cleaned[name] = value

    return cleaned


def _remove_empty(platform: str, account: dict) -> None:
    """
    Removes optional fields without a value.

    Args:
        platform (str): "youtube" or "twitter"
        account (dict): The account, changed in place

    Returns:
        None
    """
    for name in get_optional_fields(platform):
        if not account.get(name):
            account.pop(name, None)


def create_account(platform: str, fields: dict) -> dict:
    """
    Creates an account.

    Args:
        platform (str): "youtube" or "twitter"
        fields (dict): See FIELDS. The Firefox profile defaults to the one in config.json,
            the language to English. An empty profile creates a YouTube account that can
            only make drafts.

    Returns:
        account (dict): The new account

    Raises:
        ValueError: If a field is missing or its value is not usable
    """
    if platform not in PLATFORMS:
        raise ValueError(f"Unknown platform '{platform}'. Use: {', '.join(PLATFORMS)}.")

    defaults = dict.fromkeys(FIELDS[platform], "")
    if platform == "youtube":
        defaults["language"] = "English"
        defaults["firefox_profile"] = get_default_firefox_profile()

    account = {
        "id": str(uuid4()),
        **_clean_fields(platform, {**defaults, **fields}),
        "videos" if platform == "youtube" else "posts": [],
    }
    _remove_empty(platform, account)
    add_account(platform, account)

    return account


def edit_account(platform: str, account_id: str, fields: dict) -> dict:
    """
    Changes an account.

    Args:
        platform (str): "youtube" or "twitter"
        account_id (str): The account UUID
        fields (dict): The new values, see FIELDS. An empty text removes an optional one,
            see OPTIONAL_FIELDS.

    Returns:
        account (dict): The changed account

    Raises:
        ValueError: If a value is not usable
        KeyError: If there is no such account
    """
    cleaned = _clean_fields(platform, fields)

    def change(account: dict) -> None:
        account.update(cleaned)
        _remove_empty(platform, account)

    update_account(platform, account_id, change)

    return get_account(platform, account_id)


def find_account(account_id: str) -> tuple[str, dict]:
    """
    Finds an account on any platform.

    Args:
        account_id (str): The account UUID

    Returns:
        found (tuple[str, dict]): The platform and the account

    Raises:
        KeyError: If there is no such account
    """
    for platform in PLATFORMS:
        for account in get_accounts(platform):
            if account_id and account.get("id") == account_id:
                return platform, account

    raise KeyError(f"There is no account with the UUID '{account_id}'.")
