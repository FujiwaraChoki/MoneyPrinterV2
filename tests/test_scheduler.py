import os
import subprocess
import sys
import threading
import time
from datetime import datetime
from datetime import timedelta

import pytest

from automation_project import SRC_DIR, add_youtube_account, use_folder

import cache
import scheduler
import schedules


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch):
    use_folder(monkeypatch, tmp_path)
    monkeypatch.setattr(scheduler, "CHECK_INTERVAL_SECONDS", 0.02)
    yield tmp_path
    scheduler.abort()
    if scheduler._thread is not None:
        scheduler._thread.join(10)
        assert not scheduler._thread.is_alive()


def python(code, *args):
    return [sys.executable, "-c", code, *map(str, args)]


def append(path, text, seconds=0):
    """A command that writes "<", waits, and writes text and ">" to a file."""
    code = (
        "import sys, time; f = open(sys.argv[1], 'a'); f.write('<'); f.flush(); "
        "time.sleep(float(sys.argv[3])); f.write(sys.argv[2] + '>')"
    )
    return python(code, path, text, seconds)


def wait_for(condition, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError(f"Timed out, the schedules are: {schedules.list_schedules()}")


@pytest.fixture
def add_due(project, monkeypatch):
    """Adds a schedule whose time has just come, with a command that replaces cron.py."""
    commands = {}
    monkeypatch.setattr(scheduler, "build_command", lambda schedule_id, model: commands[schedule_id])

    def add(command, account_id="yt-1", minutes_ago=0):
        due_time = (datetime.now() - timedelta(minutes=minutes_ago)).strftime("%H:%M")
        schedule = schedules.add_schedule("youtube", account_id, [due_time])
        commands[schedule["id"]] = command
        # As if it had been added yesterday
        with cache.editing_entries(cache.get_schedules_cache_path(), "schedules") as entries:
            entries[-1]["changed"] = (datetime.now().astimezone() - timedelta(days=1)).isoformat()
        return schedule["id"]

    return add


def status_of(schedule_id):
    return schedules.get_schedule(schedule_id)["last_status"]


def test_due_schedules_run_once_while_the_main_thread_waits(project, add_due):
    log = project / "log"
    schedule_id = add_due(append(log, "ran"))
    scheduler.start()

    # The main thread does nothing here, like the menu that waits for input.
    wait_for(lambda: status_of(schedule_id) == "success")
    time.sleep(0.2)

    assert log.read_text() == "<ran>"
    last_run = datetime.fromisoformat(schedules.get_schedule(schedule_id)["last_run"])
    assert datetime.now().astimezone() - last_run < timedelta(seconds=10)
    assert scheduler.is_runner()


def test_a_schedule_added_by_another_process_is_noticed(project, add_due):
    log = project / "log"
    scheduler.start()
    wait_for(scheduler.is_runner)

    add_due(append(log, "ran"))

    wait_for(lambda: log.exists() and log.read_text() == "<ran>")


def test_a_failing_job_is_reported_and_does_not_stop_the_others(project, add_due, capfd):
    add_youtube_account(project, "yt-2")
    log = project / "log"
    missing = add_due([str(project / "missing-program")], minutes_ago=3)
    failing = add_due(python("raise SystemExit(3)"), "yt-2", minutes_ago=2)
    working = add_due(append(log, "ran"), "yt-3", minutes_ago=1)
    scheduler.start()

    wait_for(lambda: status_of(working) == "success")

    assert status_of(missing).startswith("failed: ")
    assert status_of(failing) == "failed: exit code 3"
    printed = capfd.readouterr().out
    assert "youtube account 'yt-1' failed: " in printed
    assert "'Channel yt-2' failed (exit code 3)" in printed


def test_the_reason_written_by_the_job_is_kept(project, add_due):
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); import config, cache; config.ROOT_DIR = sys.argv[2]\n"
        "import schedules; id = schedules.list_schedules()[0]['id']\n"
        "schedules.update_schedule(id, last_status='failed: no Firefox'); sys.exit(1)"
    )
    schedule_id = add_due(python(code, SRC_DIR, project))
    scheduler.start()

    wait_for(lambda: status_of(schedule_id) == "failed: no Firefox" and scheduler._process is None)


def test_a_problem_with_the_file_does_not_end_the_scheduler(project, add_due, monkeypatch, capfd):
    monkeypatch.setattr(scheduler, "ERROR_PAUSE_SECONDS", 0.05)
    log = project / "log"
    add_due(append(log, "ran"))
    update_schedule = schedules.update_schedule
    failures = [OSError("disk full")]

    def fail_once(*args, **fields):
        if failures:
            raise failures.pop()
        return update_schedule(*args, **fields)

    monkeypatch.setattr(scheduler, "update_schedule", fail_once)
    scheduler.start()

    wait_for(lambda: log.exists() and log.read_text() == "<ran>")
    assert "disk full" in capfd.readouterr().out


def test_jobs_wait_for_a_running_menu_action_and_can_be_removed_meanwhile(project, add_due):
    log = project / "log"

    with scheduler.exclusive_work():
        removed = add_due(append(log, "removed"), minutes_ago=2)
        add_due(append(log, "job"))
        scheduler.start()
        wait_for(scheduler.is_runner)
        time.sleep(0.2)
        assert not log.exists()
        schedules.remove_schedule(removed)

    wait_for(lambda: log.exists() and log.read_text().endswith("job>"))
    assert log.read_text() == "<job>"


def test_a_job_that_was_interrupted_by_a_crash_does_not_look_running(project):
    schedule = schedules.add_schedule("youtube", "yt-1", ["10:00"])
    schedules.update_schedule(schedule["id"], last_run=schedules.now_text(), last_status="running")

    scheduler.start()

    wait_for(lambda: status_of(schedule["id"]) == "failed: the job was interrupted")


def test_a_job_cannot_take_input_meant_for_the_menu(project):
    log = project / "log"

    scheduler._stopping.clear()
    scheduler.run_job("test", python(
        "import sys; open(sys.argv[1], 'w').write(repr(sys.stdin.read()))", log
    ))

    assert log.read_text() == "''"


# --- One at a time, across processes ---

OTHER_PROCESS = """
import sys
sys.path.insert(0, sys.argv[1])
import cache, config, scheduler
config.ROOT_DIR = scheduler.ROOT_DIR = sys.argv[2]
scheduler.CHECK_INTERVAL_SECONDS = 0.02
if sys.argv[3] == "work":
    with scheduler.exclusive_work():
        print("ready", flush=True)
        sys.stdin.readline()
else:
    scheduler.start()
    while not scheduler.is_runner():
        pass
    print("ready", flush=True)
    sys.stdin.readline()
    scheduler.shutdown()
"""


@pytest.fixture
def other_process(project):
    """Starts another MPV2 that works or runs the schedules until it is told to stop."""
    process = None

    def start(task):
        nonlocal process
        process = subprocess.Popen(
            python(OTHER_PROCESS, SRC_DIR, project, task),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        )
        assert process.stdout.readline() == "ready\n"
        return process

    yield start
    process.kill()
    process.communicate()


def test_another_process_has_to_finish_first(other_process, capfd):
    other = other_process("work")
    waited = []

    def on_wait():
        waited.append(True)
        if len(waited) == 2:
            other.stdin.write("\n")
            other.stdin.flush()

    assert scheduler.is_work_running()
    with scheduler.exclusive_work(on_wait):
        assert other.wait(10) == 0
        assert len(waited) >= 2

    assert not scheduler.is_work_running()
    assert "Waiting for it to finish" in capfd.readouterr().out


def test_a_killed_process_leaves_no_lock_behind(other_process):
    other = other_process("work")
    other.kill()
    other.wait()

    with scheduler.exclusive_work(lambda: pytest.fail("had to wait")):
        pass


def test_waiting_can_be_given_up(other_process):
    class Cancelled(BaseException):
        pass

    def cancel():
        raise Cancelled

    other = other_process("work")
    with pytest.raises(Cancelled):
        with scheduler.exclusive_work(cancel):
            pytest.fail("the other process is still working")

    other.kill()
    other.wait()
    with scheduler.exclusive_work(cancel):
        pass


def test_only_one_process_runs_the_schedules_and_the_next_one_takes_over(project, other_process, add_due):
    log = project / "log"
    assert not scheduler.is_runner_open()
    other = other_process("run")
    assert scheduler.is_runner_open()

    scheduler.start()
    time.sleep(0.2)
    assert not scheduler.is_runner()

    other.kill()
    other.wait()
    add_due(append(log, "ran"))

    wait_for(lambda: log.exists() and log.read_text() == "<ran>")
    assert scheduler.is_runner()


def test_work_can_be_nested_and_threads_wait(project):
    order = []

    def work():
        with scheduler.exclusive_work():
            order.append("thread")

    with scheduler.exclusive_work():
        with scheduler.exclusive_work():
            pass
        thread = threading.Thread(target=work)
        thread.start()
        time.sleep(0.1)
        order.append("main")

    thread.join(5)
    assert order == ["main", "thread"]
    assert not scheduler._get_file_lock("work").is_held


def test_ctrl_c_while_waiting_for_the_lock_does_not_keep_it(monkeypatch):
    # Windows raises KeyboardInterrupt only after acquire() has returned with the lock
    real_lock = scheduler._work_lock

    class LockOnWindows:
        def acquire(self, blocking=True, timeout=-1):
            if not blocking:
                return False
            real_lock.acquire()
            raise KeyboardInterrupt

        def release(self):
            real_lock.release()

    monkeypatch.setattr(scheduler, "_work_lock", LockOnWindows())
    with pytest.raises(KeyboardInterrupt):
        with scheduler.exclusive_work():
            pytest.fail("nobody released the lock")

    acquired = []

    def acquire_and_release():
        acquired.append(real_lock.acquire(timeout=1))
        real_lock.release()

    thread = threading.Thread(target=acquire_and_release)
    thread.start()
    thread.join()
    assert acquired == [True]


# --- Quitting ---

MENU = """
import fcntl, signal, sys, termios, threading, time
# A shell that runs the tests in the background ignores it
signal.signal(signal.SIGINT, signal.default_int_handler)
# So that Ctrl+C arrives, like in a real terminal
fcntl.ioctl(0, termios.TIOCSCTTY, 0)
sys.path.insert(0, sys.argv[1])
import cache, config, scheduler
config.ROOT_DIR = scheduler.ROOT_DIR = sys.argv[5]
job = [sys.executable, "-c", sys.argv[2], sys.argv[3]]
scheduler._thread = threading.Thread(target=scheduler.run_job, args=("test", job), daemon=True)
scheduler._thread.start()
while scheduler._process is None:
    time.sleep(0.01)
try:
    print("WAITING", flush=True)
    time.sleep(20)
except KeyboardInterrupt:
    print("CANCELLED", flush=True)
if sys.argv[4] == "quit":
    scheduler.abort()
else:
    scheduler.shutdown()
"""

JOB = """
import signal, sys, time
signal.signal(signal.SIGINT, signal.default_int_handler)
log = open(sys.argv[1], "ab", buffering=0)
log.write(b"<")
try:
    time.sleep(3)
    log.write(b"finished>")
except KeyboardInterrupt:
    log.write(b"stopped>")
"""


@pytest.mark.skipif(os.name == "nt", reason="needs a pseudo terminal")
@pytest.mark.parametrize("then, expected", [("wait", "<finished>"), ("quit", "<stopped>")])
def test_ctrl_c_in_the_terminal_reaches_the_job_only_when_quitting(project, then, expected):
    log = project / "log"
    terminal, app_side = os.openpty()
    app = subprocess.Popen(
        python(MENU, SRC_DIR, JOB, log, then, project),
        stdin=app_side, stdout=app_side, stderr=app_side, start_new_session=True,
    )
    os.close(app_side)

    output = b""
    try:
        while b"WAITING" not in output:
            output += os.read(terminal, 4096)
        wait_for(lambda: log.exists() and log.read_text() == "<")
        os.write(terminal, b"\x03")
        while True:
            output += os.read(terminal, 4096)
    except OSError:
        pass  # The end of a terminal on Linux
    finally:
        app.kill()
        app.wait()
        os.close(terminal)

    assert b"CANCELLED" in output
    assert b"Traceback" not in output
    assert log.read_text() == expected


@pytest.mark.skipif(os.name == "nt", reason="uses POSIX signals")
def test_a_job_that_ignores_the_stop_request_is_killed_with_its_children(project, monkeypatch):
    monkeypatch.setattr(scheduler, "JOB_STOP_TIMEOUT", 0.3)
    log = project / "log"
    command = python(
        "import signal, subprocess, sys, time\n"
        "signal.signal(signal.SIGINT, signal.SIG_IGN)\n"
        "child = subprocess.Popen(['sleep', '60'])\n"
        "open(sys.argv[1], 'w').write(f'{child.pid}\\n')\n"
        "time.sleep(60)", log
    )
    scheduler._stopping.clear()
    thread = threading.Thread(target=scheduler.run_job, args=("test", command))
    thread.start()
    wait_for(lambda: log.exists() and log.read_text().endswith("\n"))

    scheduler.abort()
    thread.join(5)

    assert not thread.is_alive()

    def is_gone():
        state = subprocess.run(
            ["ps", "-o", "stat=", "-p", log.read_text().strip()], capture_output=True, text=True
        ).stdout.strip()
        return not state or state.startswith("Z")

    wait_for(is_gone)


def test_abort_without_a_running_job_does_nothing(project, capfd):
    scheduler._stopping.clear()
    scheduler.run_job("test", python("pass"))
    capfd.readouterr()

    scheduler.abort()

    assert capfd.readouterr().out == ""


def test_shutdown_waits_for_the_running_job_and_starts_no_other(project, add_due, capfd):
    log = project / "log"
    first = add_due(append(log, "first", 0.5), minutes_ago=2)
    second = add_due(append(log, "second"), "yt-2")
    scheduler.start()
    wait_for(log.exists)

    scheduler.shutdown()
    time.sleep(0.1)

    assert log.read_text() == "<first>"
    assert (status_of(first), status_of(second)) == ("success", None)
    assert "nothing runs them while MPV2 is closed" in capfd.readouterr().out
    assert not scheduler.is_runner_open()

    # The dashboard stops it when it is closed, and the menu goes on
    scheduler.start()
    wait_for(lambda: status_of(second) == "success")


def test_a_stopped_job_does_not_run_again(project, add_due):
    log = project / "log"
    schedule_id = add_due(append(log, "job", 30))
    scheduler.start()
    wait_for(log.exists)

    scheduler.abort()

    wait_for(lambda: status_of(schedule_id) == "failed: the job was stopped")
    assert log.read_text() == "<"
    schedule = schedules.get_schedule(schedule_id)
    assert schedules.get_due_time(schedule, datetime.now() - timedelta(days=1)) is None


def test_the_command_uses_this_interpreter_and_the_model_is_optional(project):
    cron = str(project / "src" / "cron.py")

    assert scheduler.build_command("abc", "m") == [sys.executable, cron, "schedule", "abc", "m"]
    assert scheduler.build_command("abc", None) == [sys.executable, cron, "schedule", "abc"]
