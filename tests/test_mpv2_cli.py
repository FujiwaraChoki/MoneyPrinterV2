import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch


ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

_spec = importlib.util.spec_from_file_location(
    "mpv2_cli", os.path.join(ROOT_DIR, "scripts", "mpv2_cli.py")
)
mpv2_cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mpv2_cli)

import cache  # noqa: E402
import config  # noqa: E402


def _result(output: str) -> dict:
    for line in output.splitlines():
        if line.startswith("MPV2_RESULT "):
            return json.loads(line[len("MPV2_RESULT "):])
    raise AssertionError(f"No MPV2_RESULT line in output:\n{output}")


class Mpv2CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.profile = os.path.join(self.tmp.name, "profile")
        os.makedirs(self.profile)
        self.patches = [
            patch.object(cache, "ROOT_DIR", self.tmp.name),
            patch.object(config, "ROOT_DIR", self.tmp.name),
            patch.object(config, "get_verbose", return_value=False),
            patch.object(mpv2_cli, "ROOT_DIR", self.tmp.name),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def run_cli(self, *argv) -> dict:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = mpv2_cli.build_parser().parse_args(list(argv)).func(
                mpv2_cli.build_parser().parse_args(list(argv))
            )
        self.assertEqual(code, 0)
        return _result(buf.getvalue())

    def test_add_list_remove_youtube_account(self):
        created = self.run_cli(
            "accounts", "add", "youtube", "--nickname", "fin",
            "--niche", "finance", "--firefox-profile", self.profile,
        )["created"]
        self.assertEqual(created["niche"], "finance")
        self.assertEqual(created["language"], "English")
        self.assertEqual(created["videos"], [])

        listed = self.run_cli("accounts", "list", "youtube")
        self.assertEqual(listed["count"], 1)
        self.assertEqual(listed["accounts"][0]["id"], created["id"])

        self.run_cli("accounts", "remove", "youtube", "--account", created["id"])
        self.assertEqual(self.run_cli("accounts", "list", "youtube")["count"], 0)

    def test_twitter_account_requires_topic(self):
        args = mpv2_cli.build_parser().parse_args(
            ["accounts", "add", "twitter", "--nickname", "x", "--firefox-profile", self.profile]
        )
        with self.assertRaises(SystemExit):
            args.func(args)

    def test_missing_profile_is_rejected(self):
        args = mpv2_cli.build_parser().parse_args(
            ["accounts", "add", "youtube", "--nickname", "x", "--niche", "n",
             "--firefox-profile", os.path.join(self.tmp.name, "nope")]
        )
        with self.assertRaises(SystemExit):
            args.func(args)

    def test_unknown_account_is_rejected(self):
        with self.assertRaises(SystemExit):
            mpv2_cli._find_account("youtube", "does-not-exist")

    def test_upload_requires_existing_video(self):
        created = self.run_cli(
            "accounts", "add", "youtube", "--nickname", "fin",
            "--niche", "finance", "--firefox-profile", self.profile,
        )["created"]
        args = mpv2_cli.build_parser().parse_args(
            ["youtube", "upload", "--account", created["id"], "--video", "missing.mp4"]
        )
        with self.assertRaises(SystemExit):
            args.func(args)


if __name__ == "__main__":
    unittest.main()
