import os
import random
import shutil
import tempfile
import time
import zipfile
import requests

from config import get_data_dir, get_verbose, get_zip_url
from status import info, success, warning

AUDIO_EXTENSIONS = (".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac")

# Temporary files of other processes that are younger than this may still be in use
MAX_TEMP_FILE_AGE_SECONDS = 24 * 60 * 60


def build_url(youtube_video_id: str) -> str:
    """
    Builds the URL to the YouTube video.

    Args:
        youtube_video_id (str): The YouTube video ID.

    Returns:
        url (str): The URL to the YouTube video.
    """
    return f"https://www.youtube.com/watch?v={youtube_video_id}"


def get_temp_file_prefix() -> str:
    """
    Gets the prefix for the names of temporary files in the `.mp` directory. It
    tells which process they belong to.

    Returns:
        prefix (str): The prefix
    """
    return f"pid{os.getpid()}-"


def rem_temp_files() -> None:
    """
    Removes the temporary files of this process in the `.mp` directory, and old
    ones that others left behind. Newer ones may belong to a video that a CRON job
    or another instance of the app is generating right now. The caches with their
    backups and lock files are kept, and so are subdirectories.

    Returns:
        None
    """
    # Path to the `.mp` directory
    mp_dir = os.path.join(get_data_dir(), ".mp")

    if not os.path.isdir(mp_dir):
        return

    for file in os.listdir(mp_dir):
        path = os.path.join(mp_dir, file)

        # A CRON job may be using the .json.lock and .json.tmp files right now
        if (
            os.path.isdir(path)
            or file.endswith((".json", ".json.lock", ".json.tmp"))
            or ".corrupt-" in file
        ):
            continue

        try:
            if (
                not file.startswith(get_temp_file_prefix())
                and time.time() - os.path.getmtime(path) < MAX_TEMP_FILE_AGE_SECONDS
            ):
                continue

            os.remove(path)
        except FileNotFoundError:
            # Another process was faster
            continue
        except OSError as err:
            warning(f"Could not remove temporary file {path}: {err.strerror}")


def _is_audio_file(name: str) -> bool:
    """
    Checks if a file name belongs to a supported song. Hidden files are ignored,
    archives made on macOS contain a "._song.mp3" without any audio for every song.

    Args:
        name (str): The file name, without directory

    Returns:
        is_audio (bool): Whether the file is a song
    """
    return name.lower().endswith(AUDIO_EXTENSIONS) and not name.startswith(".")


def _find_songs() -> list[str]:
    """
    Finds all songs in the Songs/ directory, including its subdirectories.

    Returns:
        songs (list[str]): The paths to the songs
    """
    return [
        os.path.join(directory, name)
        for directory, _, names in os.walk(os.path.join(get_data_dir(), "Songs"))
        for name in names
        if _is_audio_file(name)
    ]


def _extract_songs(archive: zipfile.ZipFile, target_dir: str) -> int:
    """
    Extracts all songs of an archive. Entries that are not songs, are damaged
    or would end up outside of the target directory are skipped.

    Args:
        archive (zipfile.ZipFile): The opened archive
        target_dir (str): The directory to extract to

    Returns:
        count (int): The number of extracted songs
    """
    root = os.path.realpath(target_dir)
    count = 0

    for member in archive.infolist():
        if member.is_dir():
            continue

        name = member.filename.replace("\\", "/")
        if not _is_audio_file(name.rsplit("/", 1)[-1]):
            warning(f"Skipping non-audio file in archive: {member.filename}")
            continue

        target = os.path.realpath(os.path.join(root, name))
        if not target.startswith(os.path.join(root, "")):
            warning(f"Skipping suspicious path in archive: {member.filename}")
            continue

        partial = f"{target}.part"
        try:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with archive.open(member) as source, open(partial, "wb") as file:
                shutil.copyfileobj(source, file)
            os.replace(partial, target)
            count += 1
        except Exception as err:
            warning(f"Could not extract {member.filename} from archive: {err}")
            if os.path.isfile(partial):
                os.remove(partial)

    return count


def fetch_songs() -> None:
    """
    Downloads songs into the Songs/ directory to use with generated videos.
    Music is optional: problems are reported, but never raised.

    Returns:
        None
    """
    files_dir = os.path.join(get_data_dir(), "Songs")
    download_url = get_zip_url().strip()

    try:
        if not os.path.isdir(files_dir):
            os.makedirs(files_dir)
            if get_verbose():
                info(f" => Created directory: {files_dir}")
        elif _find_songs():
            return

        if not download_url:
            info(
                " => No background music available. To add some, put audio files into "
                f"{files_dir} or set zip_url in config.json."
            )
            return

        info(" => Fetching songs...")

        # Has no name on disk, so a broken download cannot be left behind
        with tempfile.TemporaryFile() as archive_file:
            with requests.get(download_url, timeout=60, stream=True) as response:
                response.raise_for_status()
                for chunk in response.iter_content(chunk_size=1024 * 1024):
                    archive_file.write(chunk)

            with zipfile.ZipFile(archive_file) as archive:
                count = _extract_songs(archive, files_dir)

        if count == 0:
            raise RuntimeError("the archive contains no usable audio files")

        success(f" => Downloaded {count} songs to {files_dir}.")
    except zipfile.BadZipFile:
        warning(
            f"Could not fetch songs: {download_url} is not a valid zip archive. "
            "Check zip_url in config.json. Videos are generated without music."
        )
    except (requests.RequestException, OSError, RuntimeError) as err:
        warning(f"Could not fetch songs: {err}. Videos are generated without music.")


def choose_random_song() -> str | None:
    """
    Chooses a random song from the Songs/ directory.

    Returns:
        song (str | None): The path to the chosen song, None if there is no music.
    """
    songs = _find_songs()
    if not songs:
        return None

    song = random.choice(songs)
    success(f" => Chose song: {os.path.basename(song)}")
    return song
