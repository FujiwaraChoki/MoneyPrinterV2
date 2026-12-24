"""Runs the FFmpeg binary that comes with imageio_ffmpeg."""

import re
import subprocess
import tempfile
import threading

from functools import lru_cache
from typing import Callable, Generator

import imageio_ffmpeg

# The last lines of a long log are the ones that explain a failure
MAX_ERROR_LINES = 6


class RenderError(RuntimeError):
    """
    Raised when a video could not be rendered. The message tells the user why.
    """


def get_ffmpeg() -> str:
    """
    Finds the FFmpeg binary.

    Returns:
        path (str): The path to the binary

    Raises:
        RenderError: If there is no binary for this system
    """
    try:
        return imageio_ffmpeg.get_ffmpeg_exe()
    except RuntimeError as e:
        raise RenderError(f"FFmpeg was not found: {e}") from e


@lru_cache(maxsize=None)
def has_filter(name: str) -> bool:
    """
    Checks if FFmpeg was built with a filter. "ass" needs libass, which not every
    build has.

    Args:
        name (str): The name of the filter

    Returns:
        has_filter (bool): Whether the filter can be used
    """
    listing = subprocess.run(
        [get_ffmpeg(), "-hide_banner", "-filters"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    ).stdout
    return re.search(rf"^\s*\S+\s+{re.escape(name)}\s", listing, re.MULTILINE) is not None


def _get_reason(log: str) -> str:
    """
    Picks the lines of a log that explain why FFmpeg failed.

    Args:
        log (str): Everything FFmpeg wrote to stderr, with the level of every line

    Returns:
        reason (str): The errors, without memory addresses and repetitions
    """
    lines = []
    for line in log.splitlines():
        match = re.match(r"((?:\[[^\]]*\] )*)\[(?:error|fatal|panic)\] (.*)", line)
        if match and match.group(2).strip():
            source = re.sub(r" @ (?:0x)?[0-9a-fA-F]+", "", match.group(1))
            text = source + match.group(2).strip()
            if text not in lines:
                lines.append(text)

    if not lines:
        # It crashed, or an old version does not write the level
        lines = [line.strip() for line in log.splitlines() if line.strip()]
    return "\n".join(lines[-MAX_ERROR_LINES:])


def run_ffmpeg(
    arguments: list[str],
    action: str,
    cwd: str | None = None,
    on_frame: Callable[[int], None] | None = None,
    feed: Generator[bytes, None, None] | None = None,
) -> tuple[dict, str]:
    """
    Runs FFmpeg until it is done. It never outlives this call: if anything is raised in
    between, Ctrl+C included, the process is killed.

    Args:
        arguments (list[str]): The arguments, without the path of the binary
        action (str): What it does, for the error message, e.g. "render the video"
        cwd (str | None): Folder to run in. Relative names need no escaping in filters.
        on_frame (Callable[[int], None] | None): Called with the number of finished frames
        feed (Generator[bytes, None, None] | None): Data for the standard input

    Returns:
        progress (dict): The last progress values, e.g. "out_time_us"
        log (str): What FFmpeg wrote to stderr

    Raises:
        RenderError: If FFmpeg fails
    """
    command = [
        get_ffmpeg(), "-hide_banner", "-y", "-nostats",
        "-loglevel", "level+info", "-progress", "pipe:1",
        *arguments,
    ]
    progress = {}
    feed_errors = []

    def write(stream) -> None:
        try:
            with stream:
                for chunk in feed:
                    try:
                        stream.write(chunk)
                    except OSError:
                        break  # FFmpeg has stopped reading, its exit code tells why
        except BrokenPipeError:
            pass  # There was something left to write when the stream was closed
        except Exception as e:
            feed_errors.append(e)
        finally:
            feed.close()

    # A file cannot fill up like a pipe that nobody reads
    with tempfile.TemporaryFile() as log_file:
        try:
            process = subprocess.Popen(
                command,
                cwd=cwd,
                stdin=subprocess.DEVNULL if feed is None else subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=log_file,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as e:
            raise RenderError(f"Could not {action}, FFmpeg does not start: {e}") from e

        writer = None
        try:
            if feed is not None:
                writer = threading.Thread(target=write, args=(process.stdin,), daemon=True)
                writer.start()

            for line in process.stdout:
                key, _, value = line.decode("utf-8", "replace").strip().partition("=")
                progress[key] = value.strip()
                if key == "frame" and on_frame and value.strip().isdigit():
                    on_frame(int(value))
            process.wait()
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            process.stdout.close()
            if writer is not None:
                writer.join()

        log_file.seek(0)
        log = log_file.read().decode("utf-8", "replace")

    if feed_errors:
        raise RenderError(f"Could not {action}: {feed_errors[0]}") from feed_errors[0]
    if process.returncode != 0:
        reason = _get_reason(log) or f"FFmpeg stopped with exit code {process.returncode}"
        raise RenderError(f"Could not {action}: {reason}")
    return progress, log
