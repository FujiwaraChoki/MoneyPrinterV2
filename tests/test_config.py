import ast
import glob
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")

if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import config


class PostBridgeConfigTests(unittest.TestCase):
    def write_config(self, directory: str, payload: dict) -> None:
        with open(os.path.join(directory, "config.json"), "w", encoding="utf-8") as handle:
            json.dump(payload, handle)

    def test_missing_platforms_uses_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            self.write_config(temp_dir, {"post_bridge": {"enabled": True}})

            with patch.object(config, "ROOT_DIR", temp_dir):
                post_bridge_config = config.get_post_bridge_config()

        self.assertEqual(post_bridge_config["platforms"], ["tiktok", "instagram"])

    def test_invalid_or_empty_platforms_do_not_expand_to_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            self.write_config(
                temp_dir,
                {
                    "post_bridge": {
                        "enabled": True,
                        "platforms": ["youtube", "tik-tok"],
                    }
                },
            )

            with patch.object(config, "ROOT_DIR", temp_dir):
                post_bridge_config = config.get_post_bridge_config()

        self.assertEqual(post_bridge_config["platforms"], [])

    def test_non_list_platforms_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            self.write_config(
                temp_dir,
                {
                    "post_bridge": {
                        "enabled": True,
                        "platforms": "tiktok",
                    }
                },
            )

            with patch.object(config, "ROOT_DIR", temp_dir):
                post_bridge_config = config.get_post_bridge_config()

        self.assertEqual(post_bridge_config["platforms"], [])

    def test_non_object_post_bridge_config_falls_back_to_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            self.write_config(
                temp_dir,
                {
                    "post_bridge": None,
                },
            )

            with patch.object(config, "ROOT_DIR", temp_dir):
                post_bridge_config = config.get_post_bridge_config()

        self.assertEqual(post_bridge_config["platforms"], ["tiktok", "instagram"])
        self.assertEqual(post_bridge_config["account_ids"], [])
        self.assertFalse(post_bridge_config["enabled"])

    def test_null_api_key_uses_the_environment(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            self.write_config(temp_dir, {"post_bridge": {"api_key": None}})

            with patch.object(config, "ROOT_DIR", temp_dir):
                with patch.dict(os.environ, {"POST_BRIDGE_API_KEY": "from-env"}):
                    self.assertEqual(config.get_post_bridge_config()["api_key"], "from-env")
                with patch.dict(os.environ, {"POST_BRIDGE_API_KEY": ""}):
                    self.assertEqual(config.get_post_bridge_config()["api_key"], "")


class ConfigFileTests(unittest.TestCase):
    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.root = temp_dir.name

        root_patch = patch.object(config, "ROOT_DIR", self.root)
        root_patch.start()
        self.addCleanup(root_patch.stop)

    def write(self, content: str | bytes | dict) -> None:
        if isinstance(content, dict):
            content = json.dumps(content, ensure_ascii=False)
        if isinstance(content, str):
            content = content.encode("utf-8")
        with open(os.path.join(self.root, "config.json"), "wb") as handle:
            handle.write(content)

    def assert_config_error(self) -> str:
        with self.assertRaises(config.ConfigError) as context:
            config.get_verbose()
        message = str(context.exception)
        self.assertIn("config.example.json", message)
        return message

    def test_missing_file(self) -> None:
        self.assertIn(self.root, self.assert_config_error())

    def test_invalid_files(self) -> None:
        contents = {
            "syntax": b'{"verbose": true,}',
            "empty": b"",
            "not an object": b"[]",
            "not utf-8": '{"email": "Zürich"}'.encode("latin-1"),
        }
        for name, content in contents.items():
            with self.subTest(name):
                self.write(content)
                self.assert_config_error()

    def test_single_backslashes_in_windows_paths_are_explained(self) -> None:
        self.write(r'{"firefox_profile": "C:\Users\me"}')
        self.assertIn("Backslashes", self.assert_config_error())

    def test_file_is_not_parsed_again_until_it_changes(self) -> None:
        self.write({"threads": 3})
        config.load_config()

        with patch.object(config.json, "load", side_effect=AssertionError("parsed again")):
            self.assertEqual(config.get_threads(), 3)
            self.assertEqual(config.get_tts_voice(), "Jasper")

        self.write({"threads": 16})
        self.assertEqual(config.get_threads(), 16)

        os.remove(os.path.join(self.root, "config.json"))
        with self.assertRaises(config.ConfigError):
            config.get_threads()

    def test_callers_cannot_change_the_cached_config(self) -> None:
        self.write({"email": {"username": "me"}})

        config.load_config()["email"]["username"] = "changed"
        config.get_email_credentials()["username"] = "changed"

        self.assertEqual(config.get_email_credentials()["username"], "me")

    def test_utf8_does_not_depend_on_the_locale(self) -> None:
        self.write(b"\xef\xbb\xbf" + '{"google_maps_scraper_niche": "Bäckerei 🥐"}'.encode())
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]); import config; "
            "config.ROOT_DIR = sys.argv[2]; "
            "assert config.get_google_maps_scraper_niche() == 'B\\xe4ckerei \\U0001f950'"
        )
        subprocess.run(
            [sys.executable, "-X", "utf8=0", "-c", code, SRC_DIR, self.root],
            env={**os.environ, "LC_ALL": "C", "PYTHONCOERCECLOCALE": "0"},
            check=True,
        )

    def test_missing_and_null_keys_use_the_defaults(self) -> None:
        getters = {
            "email": config.get_email_credentials,
            "verbose": config.get_verbose,
            "firefox_profile": config.get_firefox_profile_path,
            "headless": config.get_headless,
            "ollama_base_url": config.get_ollama_base_url,
            "ollama_model": config.get_ollama_model,
            "twitter_language": config.get_twitter_language,
            "nanobanana2_api_base_url": config.get_nanobanana2_api_base_url,
            "nanobanana2_api_key": config.get_nanobanana2_api_key,
            "nanobanana2_model": config.get_nanobanana2_model,
            "nanobanana2_aspect_ratio": config.get_nanobanana2_aspect_ratio,
            "threads": config.get_threads,
            "zip_url": config.get_zip_url,
            "is_for_kids": config.get_is_for_kids,
            "google_maps_scraper": config.get_google_maps_scraper_zip_url,
            "google_maps_scraper_niche": config.get_google_maps_scraper_niche,
            "scraper_timeout": config.get_scraper_timeout,
            "outreach_message_subject": config.get_outreach_message_subject,
            "outreach_message_body_file": config.get_outreach_message_body_file,
            "tts_voice": config.get_tts_voice,
            "assembly_ai_api_key": config.get_assemblyai_api_key,
            "stt_provider": config.get_stt_provider,
            "whisper_model": config.get_whisper_model,
            "whisper_device": config.get_whisper_device,
            "whisper_compute_type": config.get_whisper_compute_type,
            "font": config.get_font,
            "script_sentence_length": config.get_script_sentence_length,
        }
        self.assertEqual(set(getters), set(config.DEFAULTS))

        with patch.dict(os.environ):
            os.environ.pop("GEMINI_API_KEY", None)
            for content in ({}, dict.fromkeys(config.DEFAULTS)):
                self.write(content)
                for key, getter in getters.items():
                    with self.subTest(key=key, content=content):
                        self.assertEqual(getter(), config.DEFAULTS[key])

    def test_defaults_match_the_example(self) -> None:
        with open(os.path.join(ROOT_DIR, "config.example.json"), encoding="utf-8") as handle:
            example = json.load(handle)

        for key, value in config.DEFAULTS.items():
            with self.subTest(key):
                self.assertEqual(example[key], value)

    def test_partial_email_settings_are_completed(self) -> None:
        self.write({"email": {"username": "me", "smtp_port": None}})

        credentials = config.get_email_credentials()

        self.assertEqual(credentials["username"], "me")
        self.assertEqual(credentials["smtp_port"], 587)

    def test_scraper_timeout_zero_is_kept(self) -> None:
        for configured, expected in ((0, 0), (42, 42), (None, 300)):
            with self.subTest(configured):
                self.write({"scraper_timeout": configured})
                self.assertEqual(config.get_scraper_timeout(), expected)

    def test_gemini_key_falls_back_to_the_environment(self) -> None:
        with patch.dict(os.environ, {"GEMINI_API_KEY": "from-env"}):
            self.write({"nanobanana2_api_key": ""})
            self.assertEqual(config.get_nanobanana2_api_key(), "from-env")
            self.write({"nanobanana2_api_key": "from-file"})
            self.assertEqual(config.get_nanobanana2_api_key(), "from-file")

    def test_assert_folder_structure(self) -> None:
        self.write({"verbose": False})
        self.assertTrue(config.get_first_time_running())

        config.assert_folder_structure()
        config.assert_folder_structure()

        self.assertTrue(os.path.isdir(os.path.join(self.root, ".mp")))
        self.assertFalse(config.get_first_time_running())

    def test_equalize_subtitles_outside_of_the_working_directory(self) -> None:
        # The CRON job is not started from the project directory
        path = os.path.join(self.root, "subtitles.srt")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("1\n00:00:00,000 --> 00:00:04,000\nGrüße aus Zürich 🚀 extraordinarily\n\n")

        config.equalize_subtitles(path, 10)

        with open(path, encoding="utf-8") as handle:
            subtitles = list(config.srt.parse(handle.read()))
        self.assertEqual(
            [subtitle.content for subtitle in subtitles],
            ["Grüße aus", "Zürich 🚀", "extraordinarily"],
        )
        self.assertEqual(subtitles[-1].end.total_seconds(), 4)


class ProjectTests(unittest.TestCase):
    def test_root_dir_does_not_depend_on_the_started_script(self) -> None:
        output = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys; sys.path.insert(1, sys.argv[1]); import config; print(config.ROOT_DIR)",
                SRC_DIR,
            ],
            cwd=tempfile.gettempdir(),
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        self.assertEqual(output.strip(), ROOT_DIR)

    def test_every_imported_module_is_installed(self) -> None:
        # Issue 123: "No module named 'art_equalizer'" after installing the requirements
        platform_specific = {"fcntl", "msvcrt"}
        missing = set()
        files = glob.glob(os.path.join(SRC_DIR, "**", "*.py"), recursive=True)

        for path in files:
            with open(path, encoding="utf-8") as handle:
                tree = ast.parse(handle.read())
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                    names = [node.module]
                for name in names:
                    top_level = name.split(".")[0]
                    if top_level in platform_specific:
                        continue
                    if importlib.util.find_spec(top_level) is None:
                        missing.add(f"{os.path.basename(path)}: {name}")

        self.assertEqual(missing, set())


if __name__ == "__main__":
    unittest.main()
