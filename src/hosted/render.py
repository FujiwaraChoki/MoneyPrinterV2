"""Runs the slow work of all users, only a little of it at the same time."""

import json
import os
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

from contextlib import contextmanager, suppress
from typing import Callable, Iterator

from config import INCLUDED_KEY_VARIABLES, MODEL_VARIABLE, get_included_services
from web.settings import redact

SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# How often a waiting or running job looks whether it was cancelled
CHECK_SECONDS = 0.5
STOP_SECONDS = 5
LOG_CHARACTERS = 3000

COMMAND = (sys.executable, "-m", "hosted.worker")

# The only variables of the server a worker gets. The others contain passwords.
# Of those, only the keys the work itself needs are added, see run_worker().
KEPT_VARIABLES = ("PATH", "HOME", "LANG", "LC_ALL", "TZ", "HF_HOME", "HF_HUB_OFFLINE", "LD_LIBRARY_PATH")


# If the operator pays for the services, their errors tell users nothing they could use
FAILED_MESSAGE = ("This Short could not be made, and does not count. That is on our side. Please try again in a few "
                  "minutes. If it happens again, change the topic a little.")


class WorkError(RuntimeError):
    """Raised when something could not be made. The message is shown to the user."""


class WorkTimeout(WorkError):
    """Raised when something took too long."""


class Slots:
    """Lets a few jobs run at a time. The others wait in the order they came."""

    def __init__(self, count: int) -> None:
        """
        Constructor for Slots Class.

        Args:
            count (int): How many jobs may run at the same time

        Returns:
            None
        """
        self._free = count
        self._waiting: list[object] = []
        self._changed = threading.Condition()

    @property
    def waiting(self) -> int:
        """
        Counts the jobs that wait.

        Returns:
            waiting (int): The number of jobs
        """
        with self._changed:
            return len(self._waiting)

    @contextmanager
    def take(self, on_wait: Callable[[int], None]) -> Iterator[None]:
        """
        Waits for a slot and keeps it.

        Args:
            on_wait (Callable): Gets how many jobs are ahead, again and again while
                waiting. May raise to give up.

        Returns:
            None
        """
        ticket = object()
        with self._changed:
            self._waiting.append(ticket)

        try:
            while True:
                with self._changed:
                    position = self._waiting.index(ticket)
                    if position < self._free:
                        self._waiting.remove(ticket)
                        self._free -= 1
                        self._changed.notify_all()
                        break
                on_wait(position)
                with self._changed:
                    self._changed.wait(CHECK_SECONDS)
        except BaseException:
            with self._changed:
                if ticket in self._waiting:
                    self._waiting.remove(ticket)
                    self._changed.notify_all()
            raise

        try:
            yield
        finally:
            with self._changed:
                self._free += 1
                self._changed.notify_all()


def _stop(process: subprocess.Popen) -> None:
    """
    Ends a worker with everything it started.

    Args:
        process (subprocess.Popen): The worker, the first process of its group

    Returns:
        None
    """
    for number, seconds in ((signal.SIGTERM, STOP_SECONDS), (signal.SIGKILL, STOP_SECONDS)):
        with suppress(ProcessLookupError):
            os.killpg(process.pid, number)
        with suppress(subprocess.TimeoutExpired):
            process.wait(seconds)
            break
    # FFmpeg may be left if only the worker has ended
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)


def _remove_leftovers(data_dir: str) -> None:
    """
    Removes the unfinished files of a user after a job. Nobody else works in this folder.

    Args:
        data_dir (str): The folder of the user

    Returns:
        None
    """
    mp_dir = os.path.join(data_dir, ".mp")
    output_dir = os.path.join(data_dir, "output")
    with suppress(FileNotFoundError):
        for name in os.listdir(mp_dir):
            path = os.path.join(mp_dir, name)
            if os.path.isfile(path) and not name.endswith((".json", ".json.lock", ".json.tmp")) and ".corrupt-" not in name:
                with suppress(OSError):
                    os.remove(path)
        for name in os.listdir(output_dir):
            if name.startswith(".new-"):
                shutil.rmtree(os.path.join(output_dir, name), ignore_errors=True)


def _read_messages(
    process: subprocess.Popen, report: Callable[..., None], minutes: int, on_ready: Callable[[], int]
) -> dict:
    """
    Follows a worker until it ends.

    Args:
        process (subprocess.Popen): The worker
        report (Callable): Gets the stage, its fraction and a message. May raise to stop.
        minutes (int): How long the first part may take
        on_ready (Callable): Called when the worker wants to start the second part. Returns
            how many minutes that may take.

    Returns:
        message (dict): The last message with "result" or "error", empty if there is none

    Raises:
        WorkTimeout: If it takes too long
    """
    deadline = time.monotonic() + minutes * 60
    last, answer, buffer = None, {}, b""
    descriptor = process.stdout.fileno()
    while True:
        if time.monotonic() > deadline:
            hint = ("Please try again later." if get_included_services()
                    else "If the service for texts or images is slow, choose another one in Settings.")
            raise WorkTimeout(f"This took too long and was stopped. {hint}")

        is_ready, _, _ = select.select([descriptor], [], [], CHECK_SECONDS)
        if not is_ready:
            if last:
                # Notices that the job was cancelled
                report(*last)
            continue

        chunk = os.read(descriptor, 65536)
        if not chunk:
            return answer
        *lines, buffer = (buffer + chunk).split(b"\n")
        for line in lines:
            message = json.loads(line)
            if "progress" in message:
                last = message["progress"]
                report(*last)
            elif "ready" in message:
                deadline = time.monotonic() + on_ready() * 60
                with suppress(BrokenPipeError):
                    process.stdin.write(b"go\n")
                    process.stdin.flush()
            else:
                answer = message


def run_worker(
    data_dir: str, task: dict, report: Callable[..., None], minutes: int,
    on_ready: Callable[[], int] = lambda: 1,
) -> dict:
    """
    Makes something in a process of its own.

    Args:
        data_dir (str): The folder of the user
        task (dict): See hosted.worker
        report (Callable): Gets the stage, its fraction and a message. May raise to stop.
        minutes (int): When to give up
        on_ready (Callable): See _read_messages()

    Returns:
        result (dict): The result

    Raises:
        WorkError: If it did not work
    """
    names = KEPT_VARIABLES + ((*INCLUDED_KEY_VARIABLES.values(), MODEL_VARIABLE) if get_included_services() else ())
    environment = {name: os.environ[name] for name in names if name in os.environ}
    process = None

    with tempfile.TemporaryDirectory(prefix="mpv2-job-", ignore_cleanup_errors=True) as temp_dir, \
            tempfile.TemporaryFile() as log:
        environment |= {
            "MPV2_HOSTED": "1",
            "MPV2_DATA_DIR": data_dir,
            "PYTHONPATH": SRC_DIR,
            "PYTHONUNBUFFERED": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "TMPDIR": temp_dir,
            "OMP_NUM_THREADS": str(task["cores"]),
        }
        try:
            process = subprocess.Popen(
                COMMAND, cwd=temp_dir, env=environment,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, start_new_session=True,
            )
            with suppress(BrokenPipeError):
                process.stdin.write(json.dumps(task).encode() + b"\n")
                process.stdin.flush()
            answer = _read_messages(process, report, minutes, on_ready)
            exit_code = process.wait(STOP_SECONDS * 6)
        finally:
            if process is not None:
                _stop(process)
                process.stdout.close()
                with suppress(BrokenPipeError):
                    process.stdin.close()
            _remove_leftovers(data_dir)

        if "result" in answer:
            return answer["result"]
        if "error" in answer:
            if get_included_services():
                print(f"A Short was not made: {redact(answer['error'])}", file=sys.stderr)
                raise WorkError(FAILED_MESSAGE)
            # Where the files are is nothing for the page
            raise WorkError(answer["error"].replace(f"{data_dir}/", "").replace(data_dir, ""))

        log.seek(0)
        text = log.read().decode("utf-8", "replace")[-LOG_CHARACTERS:]
        print(f"A worker ended with {exit_code} and without a result:\n{text}", file=sys.stderr)
        raise WorkError("Something went wrong on our side. Please try again.")
