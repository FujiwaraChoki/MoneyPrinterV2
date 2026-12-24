import os
import signal
import sys
import time
import schedule
import threading
import subprocess

from contextlib import contextmanager, suppress
from datetime import datetime
from typing import Callable, Iterator, List, Optional

from config import ROOT_DIR
from status import error, info, success, warning

CHECK_INTERVAL_SECONDS = 1

# Ctrl+C cannot interrupt a thread that waits for a lock on Windows, so waiting
# is done in slices of this length.
LOCK_WAIT_SECONDS = 0.5

# How long a job gets to close its browser after being asked to stop.
JOB_STOP_TIMEOUT = 15

# Jobs and menu actions share the Firefox profiles, so only one of them may work
# at a time. An RLock knows its owner, so it can be released safely even if
# Ctrl+C arrives at the very moment it is acquired.
_work_lock = threading.RLock()
_thread: Optional[threading.Thread] = None

# The process of the running job. The lock is held while a job is started or
# cancelled, so that a cancelled job cannot start anymore.
_process: Optional[subprocess.Popen] = None
_process_lock = threading.RLock()


def _acquire_work_lock(waiting_message: str) -> None:
    """
    Waits until neither a job nor a menu action is running.

    Args:
        waiting_message (str): Shown if it is necessary to wait

    Returns:
        None
    """
    if _work_lock.acquire(blocking=False):
        return

    info(waiting_message)
    while not _work_lock.acquire(timeout=LOCK_WAIT_SECONDS):
        pass


@contextmanager
def exclusive_work() -> Iterator[None]:
    """
    Keeps scheduled jobs and menu actions from running at the same time. Waits
    for the running one to finish first. Ctrl+C only ends the waiting, not the job.

    Returns:
        None
    """
    try:
        _acquire_work_lock(
            " => A scheduled job is running. Waiting for it to finish (Ctrl+C to cancel)..."
        )
        yield
    finally:
        try:
            _work_lock.release()
        except RuntimeError:
            # Ctrl+C ended the waiting
            pass


def build_command(platform: str, account_id: str, model: Optional[str]) -> List[str]:
    """
    Builds the command that runs cron.py for an account.

    Args:
        platform (str): "youtube" or "twitter"
        account_id (str): The account UUID
        model (str | None): Ollama model. When None, cron.py uses the
            configured model.

    Returns:
        command (List[str]): The command
    """
    command = [
        sys.executable,
        os.path.join(ROOT_DIR, "src", "cron.py"),
        platform,
        account_id,
    ]

    if model:
        command.append(model)

    return command


def _start_process(
    label: str, command: List[str], is_scheduled: Callable[[], bool]
) -> Optional[subprocess.Popen]:
    """
    Starts the process of a job, unless the job was cancelled in the meantime.

    Args:
        label (str): What the job is for, shown to the user
        command (List[str]): The command to run
        is_scheduled (Callable): Tells whether the job still exists

    Returns:
        process (subprocess.Popen | None): The process, None if the job was cancelled
    """
    global _process

    with _process_lock:
        # Jobs that are due at the same time are collected first and then run one
        # after another, so a cancelled job can still get here.
        if not is_scheduled():
            return None

        print()
        info(f" => Starting scheduled job for {label}...")

        # In its own process group, Ctrl+C in the menu does not stop the job halfway.
        if os.name == "nt":
            options = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        else:
            options = {"start_new_session": True}

        # The menu is waiting for input on the same terminal.
        _process = subprocess.Popen(command, cwd=ROOT_DIR, stdin=subprocess.DEVNULL, **options)

        return _process


def run_job(
    label: str, command: List[str], is_scheduled: Callable[[], bool] = lambda: True
) -> None:
    """
    Runs one scheduled job. Never raises, because an exception would end the
    scheduler thread and with it every other job.

    Args:
        label (str): What the job is for, shown to the user
        command (List[str]): The command to run
        is_scheduled (Callable): Tells whether the job still exists. Nothing
            happens if it was cancelled while it was waiting for its turn.

    Returns:
        None
    """
    global _process

    # Not exclusive_work(): its message is meant for somebody waiting at the menu.
    with _work_lock:
        try:
            process = _start_process(label, command, is_scheduled)
            if process is None:
                return
            exit_code = process.wait()

            with _process_lock:
                if _process is not process:
                    # The app is exiting, see abort()
                    return
                _process = None
        except Exception as e:
            error(f"Scheduled job for {label} failed: {e}")
        else:
            if exit_code == 0:
                success(f"Scheduled job for {label} finished.")
            else:
                error(f"Scheduled job for {label} failed (exit code {exit_code}).")

        info("The menu above is still waiting for your input.", False)


def schedule_account(
    platform: str,
    account: dict,
    times: List[str],
    model: Optional[str],
) -> datetime:
    """
    Schedules the daily jobs of an account, replacing the ones it already has.

    Args:
        platform (str): "youtube" or "twitter"
        account (dict): The cached account
        times (List[str]): Times of day ("HH:MM"). When empty, the job runs
            every 24 hours, counted from now.
        model (str | None): Ollama model to use

    Returns:
        next_run (datetime): When the next job of this account runs
    """
    cancel_account(account["id"])

    label = f"{platform} account '{account['nickname']}'"
    command = build_command(platform, account["id"], model)

    jobs = []
    for job_time in times or [None]:
        job = schedule.every().day
        if job_time:
            job = job.at(job_time)
        job.do(
            run_job, label, command, is_scheduled=lambda job=job: job in schedule.get_jobs()
        ).tag(account["id"])
        jobs.append(job)

    start()

    return min(job.next_run for job in jobs)


def cancel_account(account_id: str) -> int:
    """
    Cancels all scheduled jobs of an account. One that is already running finishes.

    Args:
        account_id (str): The account UUID

    Returns:
        count (int): How many jobs were cancelled
    """
    with _process_lock:
        count = len(schedule.get_jobs(account_id))
        schedule.clear(account_id)

    return count


def start() -> None:
    """
    Starts the background thread that runs due jobs while the menu waits for
    input. Does nothing if it is already running.

    Returns:
        None
    """
    global _thread

    if _thread is not None and _thread.is_alive():
        return

    _thread = threading.Thread(target=_run_pending_jobs, name="scheduler", daemon=True)
    _thread.start()


def _run_pending_jobs() -> None:
    """
    Runs due jobs until the app exits.

    Returns:
        None
    """
    while True:
        schedule.run_pending()
        time.sleep(CHECK_INTERVAL_SECONDS)


def shutdown() -> None:
    """
    Cancels all jobs before the app exits, and lets a running one finish so
    that no half-done upload or open browser is left behind. No job can start
    after this.

    Returns:
        None
    """
    with _process_lock:
        job_count = len(schedule.get_jobs())
        schedule.clear()

    if job_count > 0:
        warning(f"{job_count} scheduled job(s) stop now, because jobs only run while this app is open.")

    _acquire_work_lock(
        " => A scheduled job is still running. Waiting for it to finish (Ctrl+C to stop it)..."
    )


def abort() -> None:
    """
    Cancels all jobs and stops the running one, before the app exits without
    waiting for it. Does nothing if no job is running.

    Returns:
        None
    """
    global _process

    with _process_lock:
        schedule.clear()
        process, _process = _process, None

    if process is None:
        return

    # Nothing can be printed anymore if the terminal was closed
    with suppress(OSError):
        info(" => Stopping the scheduled job...")

    try:
        # The job closes its browser when it is interrupted, see cron.py
        process.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT)
        process.wait(timeout=JOB_STOP_TIMEOUT)
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        # It hangs, or the user does not want to wait
        pass
    finally:
        _kill(process)

    # A daemon thread that still prints while Python shuts down can crash it.
    if _work_lock.acquire(timeout=5):
        _work_lock.release()


def _kill(process: subprocess.Popen) -> None:
    """
    Ends a job together with everything it started, such as Firefox.

    Args:
        process (subprocess.Popen): The process of the job

    Returns:
        None
    """
    if os.name == "nt":
        if process.poll() is None:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True
            )
        return

    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        # Nothing is left. macOS says so with a PermissionError.
        pass
