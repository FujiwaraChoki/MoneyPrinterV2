import os
import time

from typing import IO, Optional

if os.name == "nt":
    import msvcrt
else:
    import fcntl

# Windows has no lock that waits for longer than ten seconds
POLL_SECONDS = 0.05


def _try_lock(file: IO) -> bool:
    """
    Locks an open file for this process, without waiting.

    Args:
        file (IO): The open file

    Returns:
        locked (bool): False if another process holds the lock
    """
    try:
        if os.name == "nt":
            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False

    return True


class ProcessLock:
    """
    A lock between processes, based on a file. The operating system releases it when
    the process ends, however that happens, so it cannot be left behind. It is not
    reentrant and does not know about threads.
    """

    def __init__(self, path: str) -> None:
        """
        Creates the lock without acquiring it.

        Args:
            path (str): The lock file. It is created if needed and never removed.

        Returns:
            None
        """
        self.path: str = path
        self._file: Optional[IO] = None

    @property
    def is_held(self) -> bool:
        """
        Whether this object holds the lock.

        Returns:
            held (bool): True between acquire() and release()
        """
        return self._file is not None

    def acquire(self, blocking: bool = True) -> bool:
        """
        Acquires the lock.

        Args:
            blocking (bool): Whether to wait if another process holds it

        Returns:
            acquired (bool): False if not blocking and another process holds it
        """
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        file = open(self.path, "a+", encoding="utf-8")

        try:
            if blocking and os.name != "nt":
                fcntl.flock(file, fcntl.LOCK_EX)
            else:
                while not _try_lock(file):
                    if not blocking:
                        file.close()
                        return False
                    time.sleep(POLL_SECONDS)
        except BaseException:
            file.close()
            raise

        self._file = file
        return True

    def release(self) -> None:
        """
        Releases the lock. Does nothing if it is not held.

        Returns:
            None
        """
        file, self._file = self._file, None
        if file is None:
            return

        try:
            if os.name == "nt":
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(file, fcntl.LOCK_UN)
        finally:
            file.close()
