"""
This file contains everything needed to start and stop the Firefox instance that is used
for automation. Selenium Manager (part of Selenium 4) finds or downloads geckodriver.
"""

import os
import shutil

from typing import Optional
from selenium import webdriver
from selenium.common.exceptions import WebDriverException
from selenium.webdriver.firefox.options import Options

from config import get_headless

SNAP_FIREFOX_BINARY = "/snap/firefox/current/usr/lib/firefox/firefox"


class BrowserError(RuntimeError):
    """
    Raised when Firefox could not be started. The message tells the user what to do.
    """


def _validate_profile(profile_path: str) -> str:
    """
    Makes sure that the profile path can be used by Firefox.

    Args:
        profile_path (str): The path to the Firefox profile

    Returns:
        path (str): The absolute path to the Firefox profile
    """
    # Paths pasted from a file manager or a shell are often quoted
    cleaned = str(profile_path or "").strip().strip("\"'")

    if not cleaned:
        raise BrowserError(
            "No Firefox profile is set for this account. Open about:profiles in Firefox and "
            'use the "Root Directory" of the profile that is logged in.'
        )

    path = os.path.abspath(os.path.expanduser(cleaned))

    if not os.path.isdir(path):
        raise BrowserError(
            f"Firefox profile path does not exist or is not a directory: {path}. Open "
            'about:profiles in Firefox and use the "Root Directory" of your profile.'
        )

    if os.path.isfile(os.path.join(path, "profiles.ini")):
        raise BrowserError(
            f"{path} is the folder that contains all Firefox profiles, not a profile. Open "
            'about:profiles in Firefox and use the "Root Directory" of your profile.'
        )

    if not os.access(path, os.R_OK | os.W_OK | os.X_OK):
        raise BrowserError(
            f"Firefox profile is not writable by the current user: {path}. "
            "Firefox cannot start with a read-only profile."
        )

    return path


def _is_profile_in_use(profile_path: str) -> bool:
    """
    Checks if a running Firefox holds the lock of the profile.

    Args:
        profile_path (str): The path to the Firefox profile

    Returns:
        in_use (bool): True if another Firefox uses the profile, False otherwise
    """
    # The lock files stay on disk after Firefox exits, only the lock itself tells
    if os.name == "nt":
        lock_path = os.path.join(profile_path, "parent.lock")
        if not os.path.exists(lock_path):
            return False
        try:
            with open(lock_path, "r+b"):
                return False
        except PermissionError:
            return True

    import fcntl

    lock_path = os.path.join(profile_path, ".parentlock")
    try:
        with open(lock_path, "r+b") as file:
            fcntl.lockf(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True
    except OSError:
        # No lock file yet, or a file system without locks
        return False


def _profile_in_use_message(profile_path: str) -> str:
    """
    Builds the error message for a profile that is already in use.

    Args:
        profile_path (str): The path to the Firefox profile

    Returns:
        message (str): The error message
    """
    process = ""
    try:
        # On Linux "lock" is a link that points to "<ip>:+<pid>"
        pid = os.readlink(os.path.join(profile_path, "lock")).rpartition("+")[2]
        if pid.isdigit():
            process = f" (process {pid})"
    except OSError:
        pass

    return (
        f"The Firefox profile {profile_path} is in use by a running Firefox{process}. "
        "Close that Firefox window, or use a separate profile for MoneyPrinter, and try again."
    )


def _find_snap_firefox() -> Optional[str]:
    """
    Finds the real Firefox binary if Firefox is only installed as a snap (Ubuntu default).
    There "firefox" is a wrapper, which geckodriver rejects with "binary is not a Firefox
    executable".

    Returns:
        path (Optional[str]): The path to the binary, None if Firefox is not a snap
    """
    if not os.path.isfile(SNAP_FIREFOX_BINARY):
        return None

    launcher = shutil.which("firefox")
    if launcher is None or launcher.startswith("/snap/"):
        return SNAP_FIREFOX_BINARY

    try:
        with open(launcher, "rb") as file:
            content = file.read(4096)
    except OSError:
        return None

    if content.startswith(b"#!") and b"/snap/" in content:
        return SNAP_FIREFOX_BINARY

    return None


def _explain_start_failure(exception: Exception, profile_path: str) -> str:
    """
    Turns a Selenium start failure into an actionable message.

    Args:
        exception (Exception): The exception raised by Selenium
        profile_path (str): The path to the Firefox profile

    Returns:
        message (str): The error message
    """
    details = (getattr(exception, "msg", None) or str(exception)).split(
        "; For documentation"
    )[0].strip()
    lowered = details.lower()

    if _is_profile_in_use(profile_path):
        return _profile_in_use_message(profile_path)

    if (
        "unable to obtain driver" in lowered
        or "unable to locate or obtain driver" in lowered
        or "unable to find binary" in lowered
        or "expected browser binary location" in lowered
    ):
        return (
            "Firefox or geckodriver was not found and could not be downloaded. Install Firefox "
            "from https://www.mozilla.org/firefox/ and make sure you are online for the first "
            f"start. Details: {details}"
        )

    if "not a firefox executable" in lowered:
        return (
            "The Firefox that was found cannot be automated. Install the regular Firefox package "
            "instead of a snap or flatpak. In WSL, install Firefox inside WSL: the Windows "
            f"firefox.exe does not work there. Details: {details}"
        )

    if "unexpectedly closed" in lowered:
        return (
            "Firefox closed right after it started. Without a display, set \"headless\" to true in "
            "config.json. If the profile was last used by a newer Firefox, update Firefox or use "
            f"a new profile. Profile: {profile_path}. Details: {details}"
        )

    return f"Could not start Firefox with the profile {profile_path}. Details: {details}"


def create_firefox(profile_path: str) -> webdriver.Firefox:
    """
    Starts Firefox with an existing profile.

    Args:
        profile_path (str): The path to the Firefox profile

    Returns:
        browser (webdriver.Firefox): The running browser

    Raises:
        BrowserError: If the profile is unusable or Firefox cannot be started
    """
    path = _validate_profile(profile_path)

    if _is_profile_in_use(path):
        raise BrowserError(_profile_in_use_message(path))

    options: Options = Options()

    # Set headless state of browser
    if get_headless():
        options.add_argument("--headless")

    # Use the profile in place, so that logins are kept
    options.add_argument("-profile")
    options.add_argument(path)

    snap_binary = _find_snap_firefox()
    if snap_binary:
        options.binary_location = snap_binary

    try:
        return webdriver.Firefox(options=options)
    except (WebDriverException, OSError, ValueError) as e:
        raise BrowserError(_explain_start_failure(e, path)) from e


def quit_browser(browser: Optional[webdriver.Firefox]) -> None:
    """
    Closes the browser. Never raises, so it is safe to call while handling an error.

    Args:
        browser (Optional[webdriver.Firefox]): The browser to close, or None

    Returns:
        None
    """
    if browser is None:
        return

    try:
        browser.quit()
    except Exception:
        # Firefox is already gone (closed by the user or crashed)
        pass
