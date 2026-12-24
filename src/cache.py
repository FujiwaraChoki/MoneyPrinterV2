import os
import json
import time
import threading

from contextlib import contextmanager
from typing import Callable, List

from config import get_data_dir, is_hosted
from locks import ProcessLock
from status import warning

# Without these fields an account cannot be used
REQUIRED_ACCOUNT_FIELDS = {
    "youtube": ("id", "niche"),
    "twitter": ("id", "firefox_profile", "topic"),
}

_thread_lock = threading.RLock()
_locked_paths = set()

def get_cache_path() -> str:
    """
    Gets the path to the cache file.

    Returns:
        path (str): The path to the cache folder
    """
    return os.path.join(get_data_dir(), '.mp')

def get_afm_cache_path() -> str:
    """
    Gets the path to the Affiliate Marketing cache file.

    Returns:
        path (str): The path to the AFM cache folder
    """
    return os.path.join(get_cache_path(), 'afm.json')

def get_twitter_cache_path() -> str:
    """
    Gets the path to the Twitter cache file.

    Returns:
        path (str): The path to the Twitter cache folder
    """
    return os.path.join(get_cache_path(), 'twitter.json')

def get_youtube_cache_path() -> str:
    """
    Gets the path to the YouTube cache file.

    Returns:
        path (str): The path to the YouTube cache folder
    """
    return os.path.join(get_cache_path(), 'youtube.json')

def get_provider_cache_path(provider: str) -> str:
    """
    Gets the cache path for a supported account provider.

    Args:
        provider (str): The provider name ("twitter" or "youtube")

    Returns:
        path (str): The provider-specific cache path

    Raises:
        ValueError: If the provider is unsupported
    """
    if provider == "twitter":
        return get_twitter_cache_path()
    if provider == "youtube":
        return get_youtube_cache_path()

    raise ValueError(f"Unsupported provider '{provider}'. Expected 'twitter' or 'youtube'.")

def get_schedules_cache_path() -> str:
    """
    Gets the path to the file with the scheduled jobs.

    Returns:
        path (str): The path to the schedules file
    """
    return os.path.join(get_cache_path(), 'schedules.json')

@contextmanager
def locked(cache_path: str):
    """
    Holds an exclusive lock on a cache file, across threads and processes
    (the menu, the dashboard and the CRON jobs use the same files). Can be nested.

    Args:
        cache_path (str): The path to the cache file
    """
    with _thread_lock:
        if cache_path in _locked_paths:
            yield
            return

        # The cache file itself gets replaced on every write, so the lock needs its own file
        lock = ProcessLock(f"{cache_path}.lock")
        lock.acquire()
        _locked_paths.add(cache_path)
        try:
            yield
        finally:
            _locked_paths.discard(cache_path)
            lock.release()

def _set_aside_corrupt_file(cache_path: str) -> None:
    """
    Renames an unusable cache file, so that its content can still be recovered by hand.

    Args:
        cache_path (str): The path to the cache file

    Returns:
        None
    """
    base = f"{cache_path}.corrupt-{time.strftime('%Y%m%d-%H%M%S')}"
    backup_path = base
    attempt = 1
    while os.path.exists(backup_path):
        attempt += 1
        backup_path = f"{base}-{attempt}"

    os.replace(cache_path, backup_path)
    warning(
        f"{cache_path} is corrupted and could not be read. "
        f"Starting with an empty one, the old file was kept as {backup_path}"
    )

def _read_cache(cache_path: str, key: str) -> dict:
    """
    Reads a cache file. The lock must be held.

    Args:
        cache_path (str): The path to the cache file
        key (str): The key holding the list of entries

    Returns:
        content (dict): The parsed file, always with a list at the given key
    """
    try:
        with open(cache_path, "r", encoding="utf-8") as file:
            content = json.load(file)
    except FileNotFoundError:
        return {key: []}
    except ValueError:
        # Invalid JSON or not even text
        _set_aside_corrupt_file(cache_path)
        return {key: []}

    if content is None:
        return {key: []}

    if not isinstance(content, dict) or not isinstance(content.get(key, []), list):
        _set_aside_corrupt_file(cache_path)
        return {key: []}

    content.setdefault(key, [])
    return content

def write_json(cache_path: str, content: dict) -> None:
    """
    Writes a JSON file atomically. The lock of the file must be held.

    Args:
        cache_path (str): The path to the cache file
        content (dict): The content to write

    Returns:
        None
    """
    # Serialize first: content that is not valid JSON must not touch any file
    serialized = json.dumps(content, indent=4)
    temp_path = f"{cache_path}.tmp"

    with open(temp_path, "w", encoding="utf-8") as file:
        file.write(serialized)
        file.flush()
        os.fsync(file.fileno())

    os.replace(temp_path, cache_path)

def load_entries(cache_path: str, key: str) -> List[dict]:
    """
    Gets the entries of a cache file.

    Args:
        cache_path (str): The path to the cache file
        key (str): The key holding the list of entries

    Returns:
        entries (List[dict]): The entries
    """
    with locked(cache_path):
        return _read_cache(cache_path, key)[key]

@contextmanager
def editing_entries(cache_path: str, key: str):
    """
    Yields the entries of a cache file for in-place editing and saves them
    afterwards. Nothing is saved if the block raises.

    Args:
        cache_path (str): The path to the cache file
        key (str): The key holding the list of entries
    """
    with locked(cache_path):
        content = _read_cache(cache_path, key)
        yield content[key]
        write_json(cache_path, content)

def get_accounts(provider: str) -> List[dict]:
    """
    Gets the accounts from the cache.

    Args:
        provider (str): The provider to get the accounts for

    Returns:
        account (List[dict]): The accounts
    """
    return load_entries(get_provider_cache_path(provider), "accounts")

def check_account(provider: str, account: dict) -> None:
    """
    Checks that an account has all fields that are needed to use it. Accounts can be
    written by hand, and the first versions stored no language, so missing fields with
    an obvious default are filled in.

    Args:
        provider (str): The provider of the account ("twitter" or "youtube")
        account (dict): The account, defaults are added in place

    Returns:
        None

    Raises:
        ValueError: If a field is missing. The message names it.
    """
    account["nickname"] = account.get("nickname") or account.get("id") or "unnamed"
    if provider == "youtube":
        account["language"] = account.get("language") or "English"
    if provider == "youtube" or is_hosted():
        # Only needed to publish, see accounts.check_firefox_access()
        account["firefox_profile"] = account.get("firefox_profile") or ""

    missing = [field for field in REQUIRED_ACCOUNT_FIELDS[provider] if account.get(field) is None]

    if missing:
        raise ValueError(
            f"The account '{account['nickname']}' has no {' and no '.join(missing)}. "
            f"Add it in {get_provider_cache_path(provider)}, or create the account again."
        )

def get_account(provider: str, account_id: str) -> dict | None:
    """
    Gets a single account from the cache.

    Args:
        provider (str): The provider of the account ("twitter" or "youtube")
        account_id (str): The ID of the account

    Returns:
        account (dict | None): The account, or None if it does not exist
    """
    for account in get_accounts(provider):
        if account.get("id") == account_id:
            return account

    return None

def add_account(provider: str, account: dict) -> None:
    """
    Adds an account to the cache.

    Args:
        provider (str): The provider to add the account to ("twitter" or "youtube")
        account (dict): The account to add

    Returns:
        None
    """
    with editing_entries(get_provider_cache_path(provider), "accounts") as accounts:
        accounts.append(account)

def update_account(provider: str, account_id: str, mutate: Callable[[dict], None]) -> None:
    """
    Changes an account in the cache. The account is read, changed and written
    back under one lock, so changes made by other processes are not lost.

    Args:
        provider (str): The provider of the account ("twitter" or "youtube")
        account_id (str): The ID of the account
        mutate (Callable[[dict], None]): Gets the current account and edits it
            in place. Must not write to the cache itself.

    Returns:
        None

    Raises:
        KeyError: If the account does not exist
    """
    with editing_entries(get_provider_cache_path(provider), "accounts") as accounts:
        for account in accounts:
            if account.get("id") == account_id:
                mutate(account)
                return

        raise KeyError(f"No {provider} account with ID '{account_id}'")

def remove_account(provider: str, account_id: str) -> None:
    """
    Removes an account from the cache, together with its scheduled jobs.

    Args:
        provider (str): The provider to remove the account from ("twitter" or "youtube")
        account_id (str): The ID of the account to remove

    Returns:
        None
    """
    with editing_entries(get_provider_cache_path(provider), "accounts") as accounts:
        accounts[:] = [account for account in accounts if account.get("id") != account_id]

    if os.path.exists(get_schedules_cache_path()):
        with editing_entries(get_schedules_cache_path(), "schedules") as schedules:
            schedules[:] = [
                schedule for schedule in schedules
                if not isinstance(schedule, dict) or schedule.get("account_id") != account_id
            ]

def get_products() -> List[dict]:
    """
    Gets the products from the cache.

    Returns:
        products (List[dict]): The products
    """
    return load_entries(get_afm_cache_path(), "products")

def add_product(product: dict) -> None:
    """
    Adds a product to the cache.

    Args:
        product (dict): The product to add

    Returns:
        None
    """
    with editing_entries(get_afm_cache_path(), "products") as products:
        products.append(product)

def remove_product(product_id: str) -> bool:
    """
    Removes an affiliate product from the cache.

    Args:
        product_id (str): The ID of the product to remove

    Returns:
        removed (bool): False if there is no such product
    """
    with editing_entries(get_afm_cache_path(), "products") as products:
        count = len(products)
        products[:] = [product for product in products if product.get("id") != product_id]
        return len(products) < count

def get_results_cache_path() -> str:
    """
    Gets the path to the results cache file.

    Returns:
        path (str): The path to the results cache folder
    """
    return os.path.join(get_cache_path(), 'scraper_results.csv')
