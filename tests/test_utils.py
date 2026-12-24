import contextlib
import http.server
import io
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from unittest.mock import patch


ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")

if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import utils


class SongServer(http.server.BaseHTTPRequestHandler):
    """Serves whatever the test put into `files`, everything else is a 404."""

    files: dict[str, bytes] = {}
    requests: list[str] = []

    def do_GET(self) -> None:
        self.requests.append(self.path)
        body = self.files.get(self.path)
        self.send_response(404 if body is None else 200)
        # /cut promises more than it sends
        self.send_header("Content-Length", str(len(body or b"") + (self.path == "/cut")))
        self.end_headers()
        self.wfile.write(body or b"")

    def log_message(self, *args) -> None:
        pass


def make_zip(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


class UtilsTestCase(unittest.TestCase):
    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.root = os.path.join(temp_dir.name, "project")
        self.songs_dir = os.path.join(self.root, "Songs")
        os.mkdir(self.root)

        self.zip_url = ""
        for name, value in {
            "get_data_dir": lambda: self.root,
            "get_verbose": lambda: False,
            "get_zip_url": lambda: self.zip_url,
        }.items():
            patcher = patch.object(utils, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def write(self, *parts: str, content: bytes = b"x") -> str:
        path = os.path.join(self.root, *parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(content)
        return path

    def files_in(self, directory: str) -> set[str]:
        return {
            os.path.relpath(os.path.join(parent, name), directory).replace(os.sep, "/")
            for parent, _, names in os.walk(directory)
            for name in names
        }


class RemTempFilesTests(UtilsTestCase):
    def test_missing_directory(self) -> None:
        utils.rem_temp_files()

    def test_only_temporary_files_are_removed(self) -> None:
        keep = {
            "youtube.json",
            "youtube.json.lock",
            "youtube.json.tmp",
            "youtube.json.corrupt-20260101-120000",
            "folder/image.png",
        }
        for name in keep | {"audio.wav", "video.mp4", "subtitles.srt", "scraper_results.csv"}:
            path = self.write(".mp", *name.split("/"))
            os.utime(path, (0, 0))

        utils.rem_temp_files()

        self.assertEqual(self.files_in(os.path.join(self.root, ".mp")), keep)

    def test_files_of_a_video_that_another_process_generates_are_kept(self) -> None:
        self.write(".mp", "pid1-voice.wav")
        self.write(".mp", f"{utils.get_temp_file_prefix()}voice.wav")

        utils.rem_temp_files()

        self.assertEqual(self.files_in(os.path.join(self.root, ".mp")), {"pid1-voice.wav"})

    def test_file_that_cannot_be_removed(self) -> None:
        self.write(".mp", f"{utils.get_temp_file_prefix()}audio.wav")

        with patch.object(utils.os, "remove", side_effect=PermissionError(13, "in use")):
            with patch.object(utils, "warning") as warning:
                utils.rem_temp_files()

        warning.assert_called_once()


class ChooseSongTests(UtilsTestCase):
    def test_no_music(self) -> None:
        self.assertIsNone(utils.choose_random_song())
        os.mkdir(self.songs_dir)
        self.assertIsNone(utils.choose_random_song())
        self.write("Songs", "readme.txt")
        self.write("Songs", "__MACOSX", "._song.mp3")
        self.assertIsNone(utils.choose_random_song())

    def test_every_supported_type_is_found_also_in_folders(self) -> None:
        for name in ("song.flac", "SONG.MP3", os.path.join("album", "song.ogg")):
            with self.subTest(name):
                path = self.write("Songs", name)
                self.assertEqual(utils.choose_random_song(), path)
                os.remove(path)


class FetchSongsTests(UtilsTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), SongServer)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def fetch(self, path: str | None = None, body: bytes | None = None) -> str:
        SongServer.files = {} if body is None else {path: body}
        SongServer.requests = []
        if path:
            self.zip_url = f"http://127.0.0.1:{self.server.server_port}{path}"

        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            utils.fetch_songs()
        return output.getvalue()

    def test_no_url_is_not_an_error(self) -> None:
        output = self.fetch()

        self.assertNotIn("❌", output)
        self.assertNotIn("⚠", output)
        self.assertIn("zip_url", output)
        self.assertTrue(os.path.isdir(self.songs_dir))

    def test_songs_are_extracted(self) -> None:
        output = self.fetch(
            "/songs.zip",
            make_zip(
                {
                    "a.mp3": b"a",
                    "album/": b"",
                    "album/b.flac": b"b",
                    "wait.. what.ogg": b"c",
                    "windows\\d.wav": b"d",
                    "notes.txt": b"no",
                    "__MACOSX/._a.mp3": b"no",
                }
            ),
        )

        self.assertEqual(
            self.files_in(self.songs_dir),
            {"a.mp3", "album/b.flac", "wait.. what.ogg", "windows/d.wav"},
        )
        self.assertIn("4 songs", output)

    def test_existing_songs_are_not_downloaded_again(self) -> None:
        self.write("Songs", "album", "song.flac")

        self.fetch("/songs.zip", make_zip({"a.mp3": b"a"}))

        self.assertEqual(SongServer.requests, [])

    def test_bad_downloads_leave_nothing_behind(self) -> None:
        archive = make_zip({"a.mp3": b"a" * 5000})
        cases = {
            "/missing": None,
            "/page.zip": b"<html>Sign in</html>",
            "/half.zip": archive[: len(archive) // 2],
            "/cut": archive,
            "/no-songs.zip": make_zip({"readme.txt": b"hi"}),
        }
        for path, body in cases.items():
            with self.subTest(path):
                output = self.fetch(path, body)

                self.assertIn("Could not fetch songs", output)
                self.assertEqual(self.files_in(self.songs_dir), set())

        self.zip_url = "not a url"
        self.assertIn("Could not fetch songs", self.fetch())

    def test_damaged_song_does_not_spoil_the_others(self) -> None:
        archive = make_zip({"bad.mp3": b"BROKEN-SONG", "good.mp3": b"fine"})

        self.fetch("/songs.zip", archive.replace(b"BROKEN-SONG", b"broken-song", 1))

        self.assertEqual(self.files_in(self.songs_dir), {"good.mp3"})

    def test_songs_cannot_leave_the_songs_directory(self) -> None:
        outside = os.path.join(os.path.dirname(self.root), "outside")
        os.mkdir(outside)
        os.mkdir(self.songs_dir)
        os.symlink(outside, os.path.join(self.songs_dir, "link"))

        self.fetch(
            "/songs.zip",
            make_zip(
                {
                    "../up.mp3": b"x",
                    "..\\win.mp3": b"x",
                    "a/../../Songs-other/prefix.mp3": b"x",
                    os.path.join(outside, "absolute.mp3"): b"x",
                    "link/symlink.mp3": b"x",
                    "good.mp3": b"x",
                }
            ),
        )

        self.assertEqual(self.files_in(os.path.dirname(self.root)), {"project/Songs/good.mp3"})


class OutputTests(unittest.TestCase):
    def test_messages_do_not_crash_on_a_console_without_emojis(self) -> None:
        code = (
            "import sys; sys.path.insert(0, sys.argv[1])\n"
            "from status import error, info, question, success, warning\n"
            "from art import print_banner\n"
            "print_banner()\n"
            "for show in (error, info, success, warning): show('message 🚀')\n"
            "question('continue? ')\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", code, SRC_DIR],
            env={**os.environ, "PYTHONIOENCODING": "cp1252"},
            input=b"yes\n",
            capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(result.stdout.count(b"message"), 4)

    def test_build_url(self) -> None:
        self.assertEqual(utils.build_url("abc"), "https://www.youtube.com/watch?v=abc")


if __name__ == "__main__":
    unittest.main()
