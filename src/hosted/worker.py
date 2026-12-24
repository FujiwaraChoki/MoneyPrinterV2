"""
Makes one Short or post for one user, in a process of its own: "python -m hosted.worker".

The speech and video libraries need a lot of memory, which is free again once this ends.
Reads the task as JSON from the standard input, and writes one JSON object per line: the
progress, and at last the result or the error.
"""

import json
import os
import sys

from typing import TextIO

# Programs of other people on the same server come first
PRIORITY = 15


def _calm_down(cores: int) -> None:
    """
    Limits how much of the processor this process and FFmpeg use.

    Args:
        cores (int): The number of processor cores

    Returns:
        None
    """
    os.nice(PRIORITY)
    if hasattr(os, "sched_setaffinity"):
        available = sorted(os.sched_getaffinity(0))
        os.sched_setaffinity(0, available[-cores:])


def _work(task: dict, send) -> dict:
    """
    Does the work.

    Args:
        task (dict): "kind", "account_id" and "topic"
        send (Callable): Sends a message to the server

    Returns:
        result (dict): What the page needs to know
    """
    # Takes seconds, and must not happen before the limits are set
    import pipeline

    if task["kind"] == "post":
        return {"text": pipeline.generate_tweet(task["account_id"])}

    def report(stage: str, fraction: float, message: str = "") -> None:
        send({"progress": [stage, fraction, message]})

    draft = pipeline.create_short(task["account_id"], topic=task["topic"], on_progress=report)
    return {"draft_id": draft["id"], "title": draft.get("title") or ""}


def _open_channel() -> TextIO:
    """
    Takes the standard output for the messages. Everything that is printed goes to the
    error output from here on.

    Returns:
        channel (TextIO): Where to write the messages
    """
    channel = os.fdopen(os.dup(1), "w", encoding="utf-8", buffering=1)
    os.dup2(2, 1)
    return channel


def main() -> int:
    """
    Runs the task.

    Returns:
        exit_code (int): 0 if there is a result
    """
    channel = _open_channel()

    def send(message: dict) -> None:
        channel.write(f"{json.dumps(message)}\n")

    task = json.loads(sys.stdin.read())
    _calm_down(task["cores"])
    try:
        send({"result": _work(task, send)})
    except Exception as err:
        send({"error": str(err) or type(err).__name__})
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
