"""
Runs the slow work of the dashboard (generating and publishing) in one background
thread, one job after another. Jobs belong to the server and not to a page, so they
survive a reload of the browser.
"""
import contextvars
import functools
import threading
import time
import traceback

from dataclasses import dataclass, field
from typing import Callable
from uuid import uuid4

# Finished jobs that are still shown
MAX_FINISHED_JOBS = 30
MAX_WAITING_JOBS = 20

ACTIVE_STATUSES = ("queued", "running", "cancelling")

ProgressCallback = Callable[..., None]


class JobCancelled(BaseException):
    """
    Raised inside a job to stop it. Not an Exception, so that code which retries or
    wraps errors does not swallow it. Every "finally" on the way out still runs.
    """


class JobError(RuntimeError):
    """Raised when a job cannot be queued or cancelled. The message is shown to the user."""


@dataclass
class Job:
    """One piece of work and everything the page shows about it."""

    kind: str
    label: str
    work: Callable[[ProgressCallback], dict]
    account_id: str | None = None
    account_name: str = ""
    draft_id: str | None = None
    # Whether the job may be stopped once it runs. A half-done upload is worse than
    # a finished one.
    is_stoppable: bool = True
    id: str = field(default_factory=lambda: uuid4().hex)
    status: str = "queued"
    stage: str = ""
    fraction: float = 0.0
    message: str = ""
    # {"name", "started", "finished"} for every stage that was reached
    stages: list[dict] = field(default_factory=list)
    created: float = field(default_factory=time.time)
    started: float | None = None
    finished: float | None = None
    error: str = ""
    result: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        """
        Gets the job as plain data.

        Returns:
            job (dict): Everything except the function that does the work
        """
        return {
            "id": self.id,
            "kind": self.kind,
            "label": self.label,
            "account_id": self.account_id,
            "account_name": self.account_name,
            "draft_id": self.draft_id,
            "status": self.status,
            "stage": self.stage,
            "fraction": self.fraction,
            "message": self.message,
            "stages": [dict(stage) for stage in self.stages],
            "created": self.created,
            "started": self.started,
            "finished": self.finished,
            "error": self.error,
            "result": dict(self.result),
            "can_cancel": self.status == "queued"
            or (self.status == "running" and self.is_stoppable),
        }


class JobQueue:
    """
    A queue with a single worker thread. All methods can be called from any thread.
    """

    def __init__(self, redact: Callable[[str], str] = lambda text: text) -> None:
        """
        Constructor for JobQueue Class.

        Args:
            redact (Callable): Removes secrets from the messages of a job

        Returns:
            None
        """
        self._redact = redact
        self._jobs: list[Job] = []
        self._changed = threading.Condition()
        self._thread: threading.Thread | None = None
        self._is_closed = False
        # Goes up with every change, so that readers know when to look again
        self.version = 0

    def submit(self, job: Job) -> dict:
        """
        Adds a job to the end of the queue.

        Args:
            job (Job): The job

        Returns:
            job (dict): The queued job

        Raises:
            JobError: If the same work is already waiting or running
        """
        with self._changed:
            if self._is_closed:
                raise JobError("The dashboard is shutting down.")

            active = [other for other in self._jobs if other.status in ACTIVE_STATUSES]
            if job.draft_id and any(other.draft_id == job.draft_id for other in active):
                raise JobError("This draft is already being published.")
            if len(active) >= MAX_WAITING_JOBS:
                raise JobError("There is already a lot of work waiting. Let some of it finish first.")

            self._jobs.append(job)
            self._notify()

            if self._thread is None:
                # The hosted version keeps the user of the request in the context
                self._thread = threading.Thread(
                    target=contextvars.copy_context().run, args=(self._work,),
                    name="dashboard-jobs", daemon=True,
                )
                self._thread.start()

            return job.as_dict()

    def cancel(self, job_id: str) -> dict:
        """
        Cancels a job. A running one stops at its next progress report.

        Args:
            job_id (str): The ID of the job

        Returns:
            job (dict): The job

        Raises:
            KeyError: If there is no such job
            JobError: If the job can no longer be stopped
        """
        with self._changed:
            job = self._find(job_id)

            if job.status == "queued":
                job.status = "cancelled"
                job.finished = time.time()
            elif job.status == "running" and job.is_stoppable:
                job.status = "cancelling"
            elif job.status == "running":
                raise JobError("This cannot be stopped halfway anymore. It will finish soon.")
            elif job.status != "cancelling":
                raise JobError("This job has already ended.")

            self._notify()
            return job.as_dict()

    def snapshot(self) -> list[dict]:
        """
        Gets all jobs, newest first.

        Returns:
            jobs (list[dict]): The jobs
        """
        with self._changed:
            return [job.as_dict() for job in reversed(self._jobs)]

    def is_draft_busy(self, draft_id: str) -> bool:
        """
        Checks if a draft is used by a job.

        Args:
            draft_id (str): The ID of the draft

        Returns:
            is_busy (bool): True if a waiting or running job uses it
        """
        with self._changed:
            return any(
                job.draft_id == draft_id and job.status in ACTIVE_STATUSES for job in self._jobs
            )

    def running(self) -> dict | None:
        """
        Gets the job that is being worked on.

        Returns:
            job (dict | None): The job, or None if the worker is idle
        """
        with self._changed:
            for job in self._jobs:
                if job.status in ("running", "cancelling"):
                    return job.as_dict()

        return None

    def close(self, timeout: float | None = None) -> bool:
        """
        Drops waiting jobs, stops the running one if that is allowed and waits for it.

        Args:
            timeout (float | None): How many seconds to wait at most

        Returns:
            is_idle (bool): True if nothing is running anymore
        """
        with self._changed:
            self._is_closed = True
            for job in self._jobs:
                if job.status == "queued":
                    job.status = "cancelled"
                    job.finished = time.time()
                elif job.status == "running" and job.is_stoppable:
                    job.status = "cancelling"
            self._notify()
            thread = self._thread

        if thread is None:
            return True

        thread.join(timeout)
        return not thread.is_alive()

    def _notify(self) -> None:
        """
        Records a change. The lock must be held.

        Returns:
            None
        """
        self.version += 1
        self._changed.notify_all()

    def _find(self, job_id: str) -> Job:
        """
        Finds a job. The lock must be held.

        Args:
            job_id (str): The ID of the job

        Returns:
            job (Job): The job

        Raises:
            KeyError: If there is no such job
        """
        for job in self._jobs:
            if job.id == job_id:
                return job

        raise KeyError(job_id)

    def _forget_old_jobs(self) -> None:
        """
        Removes the oldest finished jobs. The lock must be held.

        Returns:
            None
        """
        finished = [job for job in self._jobs if job.status not in ACTIVE_STATUSES]
        for job in finished[: max(0, len(finished) - MAX_FINISHED_JOBS)]:
            self._jobs.remove(job)

    def _report(
        self, job: Job, stage: str, fraction: float, message: str = "", can_stop: bool | None = None
    ) -> None:
        """
        Records the progress of the running job.

        Args:
            job (Job): The job
            stage (str): What is being done, e.g. "images"
            fraction (float): How much of the stage is done, from 0 to 1
            message (str): Details for the user
            can_stop (bool | None): Whether the job may be stopped from now on. None
                changes nothing.

        Returns:
            None

        Raises:
            JobCancelled: If the job was cancelled
        """
        with self._changed:
            if can_stop is not None:
                job.is_stoppable = can_stop
            if job.status == "cancelling":
                if job.is_stoppable:
                    raise JobCancelled()
                # Too late, it started before it could be stopped
                job.status = "running"

            if stage != job.stage:
                self._finish_stage(job)
                known = next((entry for entry in job.stages if entry["name"] == stage), None)
                if known:
                    # It continues, every stage is shown once. The current one is the last.
                    job.stages.remove(known)
                    job.stages.append({**known, "finished": None})
                else:
                    job.stages.append({"name": stage, "started": time.time(), "finished": None})

            job.stage = stage
            job.fraction = min(1.0, max(0.0, float(fraction)))
            job.message = self._redact(str(message or ""))
            self._notify()

    def _finish_stage(self, job: Job) -> None:
        """
        Marks the current stage as finished. The lock must be held.

        Args:
            job (Job): The job

        Returns:
            None
        """
        if job.stages and job.stages[-1]["finished"] is None:
            job.stages[-1]["finished"] = time.time()

    def _next_job(self) -> Job | None:
        """
        Waits for the next job and marks it as running.

        Returns:
            job (Job | None): The job, or None if the queue was closed
        """
        with self._changed:
            while True:
                for job in self._jobs:
                    if job.status == "queued":
                        job.status = "running"
                        job.started = time.time()
                        self._notify()
                        return job
                if self._is_closed:
                    return None
                self._changed.wait()

    def _work(self) -> None:
        """
        Runs the jobs until the queue is closed.

        Returns:
            None
        """
        while (job := self._next_job()) is not None:
            status, error, result = "done", "", {}
            try:
                result = job.work(functools.partial(self._report, job))
            except JobCancelled:
                status = "cancelled"
            except Exception as err:
                # The details are for the terminal, the page only gets the message
                traceback.print_exc()
                status, error = "failed", str(err) or type(err).__name__
            except BaseException as err:
                # SystemExit in a job must not end the worker and with it all other jobs
                status, error = "failed", f"Stopped unexpectedly ({type(err).__name__})."

            with self._changed:
                if status == "done":
                    self._finish_stage(job)
                    job.fraction = 1.0
                job.status = status
                job.error = self._redact(error)
                job.result = result or {}
                job.finished = time.time()
                self._forget_old_jobs()
                self._notify()
