import threading
import time

import pytest

from automation_project import SRC_DIR  # noqa: F401 (adds src/ to sys.path)

from web.jobs import MAX_FINISHED_JOBS, MAX_WAITING_JOBS, Job, JobError, JobQueue


@pytest.fixture
def queue():
    queue = JobQueue(lambda text: text.replace("key-123", "[hidden]"))
    yield queue
    assert queue.close(5)


def wait_for(queue, job, *statuses):
    for _ in range(500):
        current = next(entry for entry in queue.snapshot() if entry["id"] == job["id"])
        if current["status"] in statuses:
            return current
        time.sleep(0.01)
    raise AssertionError(f"The job is {current['status']}, not {statuses}")


def wait_until_stoppable(queue):
    """Waits until the newest job runs and may be cancelled."""
    for _ in range(500):
        job = queue.snapshot()[0]
        if job["status"] == "running" and job["can_cancel"]:
            return
        time.sleep(0.01)
    raise AssertionError("The job cannot be cancelled")


def blocker():
    """Work that reports until it is released or cancelled."""
    release = threading.Event()

    def work(report):
        while not release.is_set():
            report("images", 0.5, "Drawing")
            time.sleep(0.005)
        return {}

    return work, release


def test_jobs_run_one_after_another_and_report_their_stages(queue):
    active, most = [], []

    def work(report):
        active.append(1)
        most.append(len(active))
        report("topic", 0.0, "Thinking")
        report("topic", 7, "Thinking hard")
        report("script", 0.25, "Writing")
        active.pop()
        return {"draft_id": "d"}

    jobs = [queue.submit(Job("create_short", f"job {number}", work)) for number in range(3)]
    done = [wait_for(queue, job, "done") for job in jobs]

    assert most == [1, 1, 1]
    assert [job["label"] for job in queue.snapshot()] == ["job 2", "job 1", "job 0"]
    assert done[0]["result"] == {"draft_id": "d"}
    assert [stage["name"] for stage in done[0]["stages"]] == ["topic", "script"]
    assert all(stage["finished"] >= stage["started"] for stage in done[0]["stages"])
    assert done[0]["started"] <= done[1]["started"] <= done[2]["started"]


def test_a_stage_that_continues_is_shown_once(queue):
    def work(report):
        for stage in ("images", "voice", "images"):
            report(stage, 0.5)

    done = wait_for(queue, queue.submit(Job("create_short", "a", work)), "done")

    assert [stage["name"] for stage in done["stages"]] == ["voice", "images"]
    assert all(stage["finished"] for stage in done["stages"])


def test_every_change_raises_the_version(queue):
    versions = [queue.version]
    work, release = blocker()
    job = queue.submit(Job("create_short", "a", work))
    wait_for(queue, job, "running")
    versions.append(queue.version)
    release.set()
    wait_for(queue, job, "done")
    versions.append(queue.version)

    assert versions == sorted(set(versions))


def test_a_running_job_is_cancelled_even_if_it_catches_every_exception(queue):
    cleaned_up = []

    def stubborn(report):
        try:
            while True:
                try:
                    report("images", 0.1, "Drawing")
                    time.sleep(0.005)
                except Exception:
                    continue
        finally:
            cleaned_up.append(True)

    job = queue.submit(Job("create_short", "a", stubborn))
    assert wait_for(queue, job, "running")["can_cancel"]
    assert queue.cancel(job["id"])["status"] == "cancelling"

    assert wait_for(queue, job, "cancelled")["error"] == ""
    assert cleaned_up == [True]
    with pytest.raises(JobError, match="already ended"):
        queue.cancel(job["id"])


def test_a_waiting_job_that_is_cancelled_never_starts(queue):
    work, release = blocker()
    ran = []
    first = queue.submit(Job("create_short", "a", work))
    second = queue.submit(Job("create_short", "b", ran.append))
    third = queue.submit(Job("create_short", "c", lambda report: {}))

    assert queue.cancel(second["id"])["status"] == "cancelled"
    release.set()
    wait_for(queue, first, "done")
    wait_for(queue, third, "done")

    assert ran == []


def test_publishing_can_only_be_cancelled_while_it_waits(queue):
    phase = {"can_stop": True}
    release = threading.Event()

    def work(report):
        while not release.is_set():
            report("upload", 0.0, "...", can_stop=phase["can_stop"])
            time.sleep(0.005)
        return {}

    job = queue.submit(Job("publish_draft", "a", work, draft_id="d", is_stoppable=False))
    wait_until_stoppable(queue)
    phase["can_stop"] = False
    time.sleep(0.05)

    assert not queue.snapshot()[0]["can_cancel"]
    with pytest.raises(JobError, match="cannot be stopped"):
        queue.cancel(job["id"])
    release.set()
    assert wait_for(queue, job, "done", "cancelled")["status"] == "done"


def test_a_cancellation_that_comes_too_late_does_not_break_an_upload(queue):
    cancelled = threading.Event()

    def work(report):
        report("upload", 0.0, "Waiting", can_stop=True)
        assert cancelled.wait(5)
        report("upload", 0.1, "Uploading", can_stop=False)
        report("upload", 0.9, "Uploading", can_stop=False)
        return {"url": "u"}

    job = queue.submit(Job("publish_draft", "a", work, is_stoppable=False))
    wait_until_stoppable(queue)
    queue.cancel(job["id"])
    cancelled.set()

    assert wait_for(queue, job, "done")["result"] == {"url": "u"}


def test_a_failed_job_tells_why_without_secrets_and_the_next_one_runs(queue, capsys):
    def fail(report):
        report("images", 0.0, "Using key-123")
        raise RuntimeError("Wrong key: key-123")

    def leave(report):
        raise SystemExit(1)

    failed = wait_for(queue, queue.submit(Job("create_short", "a", fail)), "failed")
    left = wait_for(queue, queue.submit(Job("create_short", "b", leave)), "failed")
    after = wait_for(queue, queue.submit(Job("create_short", "c", lambda report: None)), "done")

    assert failed["error"] == "Wrong key: [hidden]"
    assert failed["message"] == "Using [hidden]"
    assert "SystemExit" in left["error"]
    assert after["result"] == {}
    assert "RuntimeError" in capsys.readouterr().err


def test_a_draft_is_not_published_twice_at_the_same_time(queue):
    work, release = blocker()
    queue.submit(Job("publish_draft", "a", work, draft_id="d"))

    assert queue.is_draft_busy("d")
    with pytest.raises(JobError, match="already being published"):
        queue.submit(Job("publish_draft", "a", work, draft_id="d"))
    release.set()


def test_the_queue_has_limits(queue):
    work, release = blocker()
    for _ in range(MAX_WAITING_JOBS):
        queue.submit(Job("create_short", "a", work))
    with pytest.raises(JobError, match="a lot of work"):
        queue.submit(Job("create_short", "a", work))
    release.set()

    while any(job["finished"] is None for job in queue.snapshot()):
        time.sleep(0.01)
    for _ in range(MAX_FINISHED_JOBS):
        last = queue.submit(Job("create_short", "a", lambda report: {}))
        wait_for(queue, last, "done")
    assert len(queue.snapshot()) == MAX_FINISHED_JOBS


def test_closing_stops_the_running_job_and_drops_the_others():
    queue = JobQueue()
    work, _ = blocker()
    first = queue.submit(Job("create_short", "a", work))
    second = queue.submit(Job("create_short", "b", work))
    wait_for(queue, first, "running")

    assert queue.running()["label"] == "a"
    assert queue.close(5)
    assert [job["status"] for job in queue.snapshot()] == ["cancelled", "cancelled"]
    assert second["status"] == "queued"
    with pytest.raises(JobError, match="shutting down"):
        queue.submit(Job("create_short", "c", work))
    assert queue.running() is None
