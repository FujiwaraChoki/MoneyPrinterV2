import os
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime
from datetime import timedelta

import pytest
import schedule


ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")

if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import scheduler

ACCOUNT = {"id": "acc-1", "nickname": "Channel"}


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch):
    (tmp_path / ".mp").mkdir()
    monkeypatch.setattr(scheduler, "ROOT_DIR", str(tmp_path))
    monkeypatch.setattr(scheduler, "_work_lock", threading.RLock())
    monkeypatch.setattr(scheduler, "CHECK_INTERVAL_SECONDS", 0.02)
    schedule.clear()
    yield tmp_path
    schedule.clear()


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
    raise AssertionError("Timed out")


def make_due(monkeypatch, command, account=ACCOUNT):
    """Schedules an account through the real code, then pretends its time has come."""
    monkeypatch.setattr(scheduler, "build_command", lambda *_: command)
    scheduler.schedule_account("youtube", account, [], None)
    schedule.get_jobs(account["id"])[0].next_run = datetime.now() - timedelta(seconds=1)


def test_due_jobs_run_while_the_main_thread_waits(project, monkeypatch, capfd):
    log = project / "log"
    make_due(monkeypatch, append(log, "ran"))

    # The main thread does nothing here, like the menu that waits for input.
    wait_for(lambda: "finished" in capfd.readouterr().out)

    assert log.read_text() == "<ran>"
    assert schedule.get_jobs()[0].next_run > datetime.now() + timedelta(hours=23)


def test_a_failing_job_is_reported_and_does_not_stop_the_others(project, monkeypatch, capfd):
    log = project / "log"
    make_due(monkeypatch, [str(project / "missing-program")])
    make_due(monkeypatch, python("raise SystemExit(3)"), {"id": "acc-2", "nickname": "Two"})
    make_due(monkeypatch, append(log, "ran"), {"id": "acc-3", "nickname": "Three"})

    printed = []

    def all_done():
        printed.append(capfd.readouterr().out)
        return "'Three' finished" in "".join(printed)

    wait_for(all_done)

    output = "".join(printed)
    assert "'Channel' failed: " in output
    assert "'Two' failed (exit code 3)" in output


def test_jobs_wait_for_a_running_menu_action(project, monkeypatch):
    log = project / "log"

    with scheduler.exclusive_work():
        make_due(monkeypatch, append(log, "job"))
        time.sleep(0.3)
        assert not log.exists()

    wait_for(lambda: log.exists() and log.read_text() == "<job>")


def test_a_menu_action_waits_for_a_running_job(project, monkeypatch, capfd):
    log = project / "log"
    make_due(monkeypatch, append(log, "job", 0.5))
    wait_for(log.exists)

    with scheduler.exclusive_work():
        assert log.read_text() == "<job>"

    assert "Waiting for it to finish" in capfd.readouterr().out


def test_a_job_cannot_take_input_meant_for_the_menu(project):
    log = project / "log"

    scheduler.run_job("test", python(
        "import sys; open(sys.argv[1], 'w').write(repr(sys.stdin.read()))", log
    ))

    assert log.read_text() == "''"


def test_a_cancelled_job_that_waits_for_another_one_does_not_start(project, monkeypatch):
    log = project / "log"
    make_due(monkeypatch, append(log, "first", 0.5))
    make_due(monkeypatch, append(log, "second"), {"id": "acc-2", "nickname": "Two"})
    make_due(monkeypatch, append(log, "third"), {"id": "acc-3", "nickname": "Three"})
    wait_for(log.exists)

    assert scheduler.cancel_account("acc-2") == 1

    wait_for(lambda: log.read_text().endswith("<third>"))
    assert log.read_text() == "<first><third>"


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
    thread = threading.Thread(target=lambda: acquired.append(real_lock.acquire(timeout=1)))
    thread.start()
    thread.join()
    assert acquired == [True]


MENU = """
import fcntl, signal, sys, termios, threading, time
# A shell that runs the tests in the background ignores it
signal.signal(signal.SIGINT, signal.default_int_handler)
# So that Ctrl+C arrives, like in a real terminal
fcntl.ioctl(0, termios.TIOCSCTTY, 0)
sys.path.insert(0, sys.argv[1])
import scheduler
job = [sys.executable, "-c", sys.argv[2], sys.argv[3]]
threading.Thread(target=scheduler.run_job, args=("test", job), daemon=True).start()
while scheduler._process is None:
    time.sleep(0.01)
try:
    with scheduler.exclusive_work():
        pass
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
        python(MENU, SRC_DIR, JOB, log, then),
        stdin=app_side, stdout=app_side, stderr=app_side, start_new_session=True,
    )
    os.close(app_side)

    output = b""
    try:
        while b"Waiting for it" not in output:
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
    scheduler.run_job("test", python("pass"))
    capfd.readouterr()

    scheduler.abort()

    assert capfd.readouterr().out == ""


def test_shutdown_waits_for_the_running_job_and_starts_no_other(project, monkeypatch, capfd):
    log = project / "log"
    make_due(monkeypatch, append(log, "first", 0.5))
    make_due(monkeypatch, append(log, "second"), {"id": "acc-2", "nickname": "Two"})
    wait_for(log.exists)

    scheduler.shutdown()
    time.sleep(0.2)

    assert log.read_text() == "<first>"
    assert "2 scheduled job(s) stop now" in capfd.readouterr().out


def test_the_command_uses_this_interpreter_and_the_model_is_optional(project):
    cron = str(project / "src" / "cron.py")

    assert scheduler.build_command("twitter", "acc-1", "m") == [sys.executable, cron, "twitter", "acc-1", "m"]
    assert scheduler.build_command("twitter", "acc-1", None) == [sys.executable, cron, "twitter", "acc-1"]


def test_the_earliest_run_is_returned(monkeypatch):
    monkeypatch.setattr(scheduler, "start", lambda: None)

    next_run = scheduler.schedule_account("twitter", ACCOUNT, ["18:00", "08:00", "12:00"], None)

    assert next_run == min(job.next_run for job in schedule.get_jobs())
    assert next_run <= datetime.now() + timedelta(hours=14)
