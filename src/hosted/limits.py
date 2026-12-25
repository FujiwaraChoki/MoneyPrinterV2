"""What the operator of a hosted version sets with environment variables."""

import os

from dataclasses import dataclass
from urllib.parse import urlsplit

from config import INCLUDED_KEY_VARIABLES


class LimitsError(RuntimeError):
    """Raised when an environment variable cannot be used. The message names it."""


def _get_number(name: str, default: int, minimum: int = 1) -> int:
    """
    Reads a whole number.

    Args:
        name (str): The environment variable
        default (int): Used if it is not set
        minimum (int): The smallest value that makes sense

    Returns:
        number (int): The number

    Raises:
        LimitsError: If it is something else
    """
    text = os.environ.get(name, "").strip()
    if not text:
        return default
    if not text.isdecimal() or int(text) < minimum:
        raise LimitsError(f"{name} must be a whole number of at least {minimum}, not '{text}'.")
    return int(text)


@dataclass(frozen=True)
class Limits:
    """The settings of the server. The defaults are for a small one that also does other things."""

    # Where people open it, and the folder everything is stored in
    public_url: str
    data_dir: str
    contact: str = ""
    source_url: str = "https://github.com/FujiwaraChoki/MoneyPrinterV2"

    max_users: int = 500
    # Videos that are rendered at the same time, for all users together
    render_slots: int = 1
    # Processor cores for one video. It also runs with a low priority.
    render_cores: int = 3
    render_minutes: int = 10
    # Texts and images only wait for other services, so several users can do that at the
    # same time
    prepare_slots: int = 4
    prepare_minutes: int = 5

    # Per user
    shorts_per_day: int = 3
    # Only with a subscription, see hosted.billing
    shorts_per_month: int = 60
    shorts_waiting: int = 2
    shorts_kept: int = 10
    accounts: int = 10
    user_megabytes: int = 1000
    days_kept: int = 7

    # For all users together
    total_shorts_per_day: int = 40
    # Without a subscription. Each one needs about seven searches at Pexels, which allows
    # 200 per hour and 20,000 per month.
    previews_per_day: int = 3
    total_previews_per_day: int = 40
    total_previews_per_hour: int = 12
    total_waiting: int = 20
    total_gigabytes: int = 20
    # Nothing new is made if the disk of the server has less than this
    free_gigabytes: int = 10
    # For people who sign up. Users who forgot their password have as many again.
    emails_per_day: int = 200

    @property
    def host(self) -> str:
        """
        Gets the name in the address bar.

        Returns:
            host (str): For example "mp.example.com", with a port if there is one
        """
        return urlsplit(self.public_url).netloc.lower()

    @property
    def is_https(self) -> bool:
        """
        Checks if the connection is encrypted, which only local tests do without.

        Returns:
            is_https (bool): Whether the address starts with https
        """
        return self.public_url.startswith("https://")


def load_limits() -> Limits:
    """
    Reads the environment.

    Returns:
        limits (Limits): The settings

    Raises:
        LimitsError: If one is missing or cannot be used
    """
    url = os.environ.get("MPV2_PUBLIC_URL", "").strip().rstrip("/")
    parts = urlsplit(url)
    is_local = parts.hostname in ("127.0.0.1", "localhost")
    if not parts.netloc or parts.path or parts.scheme != "https" and not (is_local and parts.scheme == "http"):
        raise LimitsError("MPV2_PUBLIC_URL must be the address people open, like https://mp.example.com.")

    data_dir = os.environ.get("MPV2_HOSTED_DATA", "").strip()
    if not os.path.isabs(data_dir):
        raise LimitsError("MPV2_HOSTED_DATA must be the full path of a folder.")

    keys = [name for name in INCLUDED_KEY_VARIABLES.values() if os.environ.get(name, "").strip()]
    if len(keys) == 1:
        raise LimitsError(f"Set both of {' and '.join(INCLUDED_KEY_VARIABLES.values())}, or none of them.")

    texts = {
        "contact": os.environ.get("MPV2_CONTACT", "").strip(),
        "source_url": os.environ.get("MPV2_SOURCE_URL", "").strip() or Limits.source_url,
    }
    numbers = {
        name: _get_number(f"MPV2_{name.upper()}", field.default)
        for name, field in Limits.__dataclass_fields__.items() if field.type is int
    }
    return Limits(public_url=url, data_dir=data_dir, **texts, **numbers)
