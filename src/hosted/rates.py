"""Slows down who does something too often."""

import threading
import time

DAY = 24 * 60 * 60

MAX_KEYS = 20000
MAX_TIMES = 999


class RateLimiter:
    """Counts how often something happened. Forgets everything with a restart."""

    def __init__(self) -> None:
        """
        Constructor for RateLimiter Class.
        """
        self._times: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def is_over(self, key: str, limit: int, seconds: float) -> bool:
        """
        Checks a limit without counting.

        Args:
            key (str): What is counted, e.g. "login 192.0.2.1"
            limit (int): How often it may happen
            seconds (float): In which time

        Returns:
            is_over (bool): True if it happened too often
        """
        with self._lock:
            return self._count(key, seconds) >= limit

    def add(self, key: str) -> None:
        """
        Counts something.

        Args:
            key (str): What is counted

        Returns:
            None
        """
        with self._lock:
            self._add(key)

    def allow(self, key: str, limit: int, seconds: float) -> bool:
        """
        Counts something if that is still allowed.

        Args:
            key (str): What is counted
            limit (int): How often it may happen
            seconds (float): In which time

        Returns:
            is_allowed (bool): False if it happened too often
        """
        with self._lock:
            if self._count(key, seconds) >= limit:
                return False
            self._add(key)
            return True

    def take_back(self, key: str) -> None:
        """
        Forgets the last time something was counted.

        Args:
            key (str): What is counted

        Returns:
            None
        """
        with self._lock:
            if self._times.get(key):
                self._times[key].pop()

    def _count(self, key: str, seconds: float) -> int:
        """
        Counts the last times. The lock must be held.

        Args:
            key (str): What is counted
            seconds (float): How far to look back

        Returns:
            count (int): How often it happened
        """
        now = time.monotonic()
        return sum(now - then < seconds for then in self._times.get(key, ()))

    def _add(self, key: str) -> None:
        """
        Remembers that something happened now. The lock must be held.

        Args:
            key (str): What is counted

        Returns:
            None
        """
        now = time.monotonic()
        if len(self._times) > MAX_KEYS:
            self._times = {name: times for name, times in self._times.items() if times and now - times[-1] < DAY}
        self._times[key] = [*self._times.get(key, [])[-MAX_TIMES:], now]
