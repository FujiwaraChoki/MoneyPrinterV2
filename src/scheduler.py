import os
import signal
import sys
import threading
import time
import subprocess

from contextlib import contextmanager, suppress
from datetime import datetime, timedelta
from typing import Callable, Iterator, List, Optional

import drafts

from cache import get_account, get_cache_path
from config import ROOT_DIR
from llm_provider import get_active_model
from locks import ProcessLock
from schedules import RUNNING, SUCCESS, get_due_time, get_schedule, list_schedules, now_text, update_schedule
from status import error, info, success, warning

CHECK_INTERVAL_SECONDS = 2

# After an unexpected problem, so that the same message is not repeated all the time
ERROR_PAUSE_SECONDS = 60

# A job is still started if its time was this long before the scheduler was opened
START_GRACE = timedelta(minutes=5)

# Ctrl+C cannot interrupt a thread that waits for a lock on Windows, so waiting
# is done in slices of this length.
LOCK_WAIT_SECONDS = 0.5

# How long a job gets to close its browser after being asked to stop.
JOB_STOP_TIMEOUT = 15

# The menu, the dashboard, the command line and the scheduled jobs share the Firefox
# profiles, so only one of them may work at a time. The first lock is for the threads of
# this process, the second one (see _get_file_lock) for all processes. An RLock knows its
# owner, so it can be released safely even if Ctrl+C arrives at the very moment it is
# acquired.
_work_lock = threading.RLock()
_work_owner: Optional[int] = None
_work_depth = 0

_file_locks: dict = {}

_thread: Optional[threading.Thread] = None
_stopping = threading.Event()

# The process of the running job. The lock is held while a job is started or stopped, so
# that no job can start anymore once the app is exiting.
_process: Optional[subprocess.Popen] = None
_process_lock = threading.RLock()


def _get_file_lock(name: str) -> ProcessLock:
    """
    Gets one of the locks between processes: "work" is held while something is generated
    or published, "runner" by the process that starts the scheduled jobs.

    Args:
        name (str): The name of the lock

    Returns:
        lock (ProcessLock): The lock, always the same object for the same file
    """
    path = os.path.join(get_cache_path(), f"{name}.json.lock")
    return _file_locks.setdefault(path, ProcessLock(path))


def _try_work_lock(timeout: float = 0) -> bool:
    """
    Tries to become the only one who works.

    Args:
        timeout (float): How long to wait for the other threads of this process

    Returns:
        acquired (bool): False if someone else is working
    """
    global _work_depth, _work_owner

    acquired = _work_lock.acquire(timeout=timeout) if timeout else _work_lock.acquire(blocking=False)
    if not acquired:
        return False

    try:
        file_lock = _get_file_lock("work")
        if not file_lock.is_held and not file_lock.acquire(blocking=False):
            _work_lock.release()
            return False
    except OSError:
        _work_lock.release()
        raise

    _work_owner = threading.get_ident()
    _work_depth += 1
    return True


def _release_work_lock() -> None:
    """
    Undoes one successful _try_work_lock().

    Returns:
        None
    """
    global _work_depth, _work_owner

    _work_depth -= 1
    if _work_depth == 0:
        _work_owner = None
        _get_file_lock("work").release()
    _work_lock.release()


@contextmanager
def exclusive_work(on_wait: Optional[Callable[[], None]] = None) -> Iterator[None]:
    """
    Keeps everything that uses a browser or the graphics card from running at the same
    time: menu actions, the dashboard, commands and scheduled jobs, in all processes.
    Waits for the running one to finish first. Ctrl+C only ends the waiting. Can be nested.

    Args:
        on_wait (Callable | None): Called again and again while waiting, may raise to
            give up

    Returns:
        None
    """
    thread_id = threading.get_ident()
    depth_before = _work_depth if _work_owner == thread_id else 0
    is_acquired = False
    try:
        is_acquired = _try_work_lock()
        if not is_acquired:
            info(" => Something else is running. Waiting for it to finish (Ctrl+C to cancel)...")

        while not is_acquired:
            if on_wait is not None:
                on_wait()
            started = time.monotonic()
            is_acquired = _try_work_lock(LOCK_WAIT_SECONDS)
            if not is_acquired:
                # Another process has the lock, which is noticed without any waiting
                time.sleep(max(0, LOCK_WAIT_SECONDS - (time.monotonic() - started)))

        yield
    finally:
        # Ctrl+C may have ended the waiting just after the lock was acquired
        if is_acquired or (_work_owner == thread_id and _work_depth > depth_before):
            _release_work_lock()
        else:
            with suppress(RuntimeError):
                _work_lock.release()


def is_work_running() -> bool:
    """
    Checks whether something is being generated or published, in any process.

    Returns:
        running (bool): True if exclusive_work() would have to wait
    """
    if not _try_work_lock():
        return True

    _release_work_lock()
    return False


def recover_drafts() -> None:
    """
    Corrects drafts whose publishing was ended by a crash. They would stay "publishing"
    forever otherwise. Does nothing while something is running, and never waits.

    Returns:
        None
    """
    if not any(draft["status"] == "publishing" for draft in drafts.list_drafts()):
        return
    if not _try_work_lock():
        return

    try:
        # Nobody else can start to publish while this lock is held
        drafts.fail_interrupted_drafts()
    finally:
        _release_work_lock()


def is_runner() -> bool:
    """
    Checks whether this process starts the scheduled jobs.

    Returns:
        is_runner (bool): False if it does not, or another process was first
    """
    return _get_file_lock("runner").is_held


def is_runner_open() -> bool:
    """
    Checks whether any process starts the scheduled jobs right now.

    Returns:
        is_open (bool): False if no schedule would run
    """
    if is_runner():
        return True

    lock = ProcessLock(_get_file_lock("runner").path)
    if not lock.acquire(blocking=False):
        return True

    lock.release()
    return False


def build_command(schedule_id: str, model: Optional[str]) -> List[str]:
    """
    Builds the command that runs a schedule once.

    Args:
        schedule_id (str): The schedule ID
        model (str | None): The language model. When None, cron.py uses the
            configured model.

    Returns:
        command (List[str]): The command
    """
    command = [
        sys.executable,
        os.path.join(ROOT_DIR, "src", "cron.py"),
        "schedule",
        schedule_id,
    ]

    if model:
        command.append(model)

    return command


def describe_schedule(schedule: dict) -> str:
    """
    Describes what a schedule is for.

    Args:
        schedule (dict): The schedule

    Returns:
        label (str): For example "youtube account 'Channel'"
    """
    account = get_account(schedule["platform"], schedule["account_id"]) or {}
    return f"{schedule['platform']} account '{account.get('nickname') or schedule['account_id']}'"


def _get_output() -> Optional[int]:
    """
    Gets where a job has to print to. It would ignore that sys.stdout was redirected, for
    example by the command line, which only prints JSON to the real one.

    Returns:
        output (int | None): The file descriptor of sys.stdout, None if it has none
    """
    try:
        return sys.stdout.fileno()
    except (AttributeError, OSError, ValueError):
        return None


def _start_process(label: str, command: List[str]) -> Optional[subprocess.Popen]:
    """
    Starts the process of a job, unless the app is exiting.

    Args:
        label (str): What the job is for, shown to the user
        command (List[str]): The command to run

    Returns:
        process (subprocess.Popen | None): The process, None if the app is exiting
    """
    global _process

    with _process_lock:
        if _stopping.is_set():
            return None

        print()
        info(f" => Starting scheduled job for {label}...")

        # In its own process group, Ctrl+C in the menu does not stop the job halfway.
        if os.name == "nt":
            options = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        else:
            options = {"start_new_session": True}

        # The menu is waiting for input on the same terminal.
        _process = subprocess.Popen(
            command, cwd=ROOT_DIR, stdin=subprocess.DEVNULL, stdout=_get_output(), **options
        )

        return _process


def run_job(label: str, command: List[str]) -> Optional[int]:
    """
    Runs a scheduled job in its own process and waits for it.

    Args:
        label (str): What the job is for, shown to the user
        command (List[str]): The command to run

    Returns:
        exit_code (int | None): The exit code, None if the app is exiting
    """
    global _process

    process = _start_process(label, command)
    if process is None:
        return None
    exit_code = process.wait()

    with _process_lock:
        if _process is not process:
            # The app is exiting, see abort()
            return None
        _process = None

    if exit_code == 0:
        success(f"Scheduled job for {label} finished.")
    else:
        error(f"Scheduled job for {label} failed (exit code {exit_code}).")

    return exit_code


def _run_schedule(schedule: dict) -> None:
    """
    Runs a schedule that is due.

    Args:
        schedule (dict): The schedule

    Returns:
        None
    """
    schedule_id = schedule["id"]
    # First of all. If this fails, the job must not start, because it would be due forever.
    update_schedule(schedule_id, last_run=now_text(), last_status=RUNNING)

    status = "failed: the job was stopped"
    try:
        exit_code = run_job(
            describe_schedule(schedule), build_command(schedule_id, get_active_model())
        )
        if exit_code is not None:
            status = SUCCESS if exit_code == 0 else f"failed: exit code {exit_code}"
    except OSError as e:
        status = f"failed: {e}"
        error(f"Scheduled job for {describe_schedule(schedule)} failed: {e}")
    finally:
        # The job itself writes down the reason of a failure, unless it crashed
        current = get_schedule(schedule_id)
        if current is not None and current["last_status"] == RUNNING:
            update_schedule(schedule_id, last_status=status)

    if not _stopping.is_set():
        info("Waiting for the next scheduled job.", False)


def _run_due_schedule(runner_since: datetime) -> None:
    """
    Runs the schedule that has been due the longest, if there is one. While something
    else is running it stays due, and can still be changed or removed.

    Args:
        runner_since (datetime): When this process became the runner

    Returns:
        None
    """
    due = []
    for schedule in list_schedules():
        due_time = get_due_time(schedule, runner_since - START_GRACE)
        if due_time is not None:
            due.append((due_time, schedule))

    if due and not is_work_running():
        _run_schedule(min(due, key=lambda entry: entry[0])[1])


def _forget_interrupted_runs() -> None:
    """
    Corrects schedules whose job was ended by a crash. Must only be called by the runner.

    Returns:
        None
    """
    if is_work_running():
        return

    for schedule in list_schedules():
        if schedule["last_status"] == RUNNING:
            update_schedule(schedule["id"], last_status="failed: the job was interrupted")


def _run_until_stopped() -> None:
    """
    Runs due schedules until the app exits. Only one process does that at a time, the
    others take over when it is closed.

    Returns:
        None
    """
    runner_lock = _get_file_lock("runner")
    runner_since = datetime.now()

    try:
        while not _stopping.is_set():
            pause = CHECK_INTERVAL_SECONDS
            try:
                if not runner_lock.is_held:
                    if runner_lock.acquire(blocking=False):
                        runner_since = datetime.now()
                        _forget_interrupted_runs()

                if runner_lock.is_held:
                    _run_due_schedule(runner_since)
            except Exception as e:
                # The other schedules still have to run
                error(f"The scheduler has a problem: {str(e) or type(e).__name__}")
                pause = ERROR_PAUSE_SECONDS
            _stopping.wait(pause)
    finally:
        runner_lock.release()


def start() -> None:
    """
    Starts the background thread that runs due schedules. Does nothing if it is already
    running.

    Returns:
        None
    """
    global _thread

    if _thread is not None and _thread.is_alive():
        if not _stopping.is_set():
            return
        _thread.join()

    _stopping.clear()
    _thread = threading.Thread(target=_run_until_stopped, name="scheduler", daemon=True)
    _thread.start()


def shutdown() -> None:
    """
    Stops starting jobs before the app exits, and lets a running one finish so that no
    half-done upload or open browser is left behind.

    Returns:
        None
    """
    with _process_lock:
        _stopping.set()
        is_job_running = _process is not None

    if is_job_running:
        info(" => A scheduled job is still running. Waiting for it to finish (Ctrl+C to stop it)...")

    was_runner = is_runner()
    while _thread is not None and _thread.is_alive():
        # In slices, see LOCK_WAIT_SECONDS
        _thread.join(LOCK_WAIT_SECONDS)

    if was_runner and any(schedule["enabled"] for schedule in list_schedules()):
        if not is_runner_open():
            warning(
                "Your schedules are saved, but nothing runs them while MPV2 is closed. Open the "
                "app, the dashboard or 'python src/cli.py schedule run' to continue."
            )


def abort() -> None:
    """
    Stops the running job, before the app exits without waiting for it. No job can start
    after this. Does nothing if no job is running.

    Returns:
        None
    """
    global _process

    with _process_lock:
        _stopping.set()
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
    if _thread is not None and _thread is not threading.current_thread():
        _thread.join(5)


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
