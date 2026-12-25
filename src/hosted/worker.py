"""
Makes one Short, or something that leads to one, for one user, in a process of its own: "python -m hosted.worker".

The speech and video libraries need a lot of memory, which is free again once this ends.
Reads the task as one line of JSON from the standard input, and writes one JSON object per
line: the progress, and at last the result or the error. Before the part that needs the
processor, it writes "ready" and waits until the server lets it continue.
"""

import json
import os
import sys

from typing import TextIO

# About a minute. A video without an end would keep everybody else waiting.
MAX_SCRIPT_LENGTH = 1000

# Programs of other people on the same server come first
PRIORITY = 15

START_TOPICS = 3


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
        task (dict): "kind" and what it needs. "short" (or none) and "preview" need
            "account_id" and "topic", "start" needs "subject", "language" and "persona".
        send (Callable): Sends a message to the server

    Returns:
        result (dict): What the page needs to know
    """
    # Takes seconds, and must not happen before the limits are set
    import storyboard

    if task.get("kind") == "start":
        send({"progress": ["ideas", 0.0, "Thinking of ideas"]})
        writer = storyboard.StoryWriter(task["subject"], task["language"], task["persona"])
        return writer.write_start(START_TOPICS)

    import pipeline

    storyboard.MAX_SCRIPT_LENGTH = MAX_SCRIPT_LENGTH
    may_render = False

    def report(stage: str, fraction: float, message: str = "") -> None:
        nonlocal may_render
        if stage == "voice" and not may_render:
            send({"ready": True})
            if not sys.stdin.readline():
                raise SystemExit("The server is gone")
            may_render = True
        send({"progress": [stage, fraction, message]})

    if task.get("kind") == "preview":
        preview = pipeline.create_preview(
            task["account_id"], task["topic"], lambda *progress: send({"progress": progress})
        )
        return {"preview_id": preview["id"]}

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

    task = json.loads(sys.stdin.readline())
    _calm_down(task["cores"])
    try:
        send({"result": _work(task, send)})
    except Exception as err:
        send({"error": str(err) or type(err).__name__})
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
