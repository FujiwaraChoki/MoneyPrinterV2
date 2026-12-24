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


class ConfigFolderTestCase(unittest.TestCase):
    """Gives every test its own folder for config.json."""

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


class ConfigFileTests(ConfigFolderTestCase):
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
            "llm_provider": config.get_llm_provider,
            "ollama_base_url": config.get_ollama_base_url,
            "ollama_model": config.get_ollama_model,
            "chatgpt_model": config.get_chatgpt_model,
            "openai_api_key": config.get_openai_api_key,
            "openai_model": config.get_openai_model,
            "openrouter_api_key": config.get_openrouter_api_key,
            "openrouter_model": config.get_openrouter_model,
            "groq_api_key": config.get_groq_api_key,
            "groq_model": config.get_groq_model,
            "custom_llm_base_url": config.get_custom_llm_base_url,
            "custom_llm_api_key": config.get_custom_llm_api_key,
            "custom_llm_model": config.get_custom_llm_model,
            "image_provider": config.get_image_provider,
            "openai_image_base_url": config.get_openai_image_base_url,
            "openai_image_api_key": config.get_openai_image_api_key,
            "openai_image_model": config.get_openai_image_model,
            "openai_image_size": config.get_openai_image_size,
            "pexels_api_key": config.get_pexels_api_key,
            "tts_provider": config.get_tts_provider,
            "edge_tts_voice": config.get_edge_tts_voice,
            "openai_tts_base_url": config.get_openai_tts_base_url,
            "openai_tts_api_key": config.get_openai_tts_api_key,
            "openai_tts_model": config.get_openai_tts_model,
            "openai_tts_voice": config.get_openai_tts_voice,
            "youtube_visibility": config.get_youtube_visibility,
            "caption_style": config.get_caption_style,
            "dashboard_password": config.get_dashboard_password,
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
            "outreach_max_emails": config.get_outreach_max_emails,
            "outreach_email_pause": config.get_outreach_email_pause,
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
            for name in ("GEMINI", "OPENAI", "OPENROUTER", "GROQ", "PEXELS"):
                os.environ.pop(f"{name}_API_KEY", None)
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

    def test_every_api_key_is_listed_as_secret(self) -> None:
        with open(os.path.join(ROOT_DIR, "config.example.json"), encoding="utf-8") as handle:
            example = json.load(handle)

        paths = set()
        for key, value in example.items():
            children = [f"{key}.{child}" for child in value] if isinstance(value, dict) else [key]
            paths.update(path for path in children if path.endswith(("_key", "password")))
        self.assertEqual(set(config.SECRET_KEYS), paths)

    def test_unknown_choices_are_explained(self) -> None:
        getters = {
            "llm_provider": config.get_llm_provider,
            "image_provider": config.get_image_provider,
            "tts_provider": config.get_tts_provider,
            "youtube_visibility": config.get_youtube_visibility,
        }
        for key, getter in getters.items():
            with self.subTest(key):
                self.write({key: "nope"})
                with self.assertRaisesRegex(config.ConfigError, f"{key} 'nope'.*Use one of"):
                    getter()
                self.write({key: f" {config.DEFAULTS[key].upper()} "})
                self.assertEqual(getter(), config.DEFAULTS[key])

    def test_model_of_the_configured_provider(self) -> None:
        for provider in config.LLM_PROVIDERS:
            with self.subTest(provider):
                key = "custom_llm_model" if provider == "custom" else f"{provider}_model"
                self.write({"llm_provider": provider, key: "mine"})
                self.assertEqual(config.get_llm_model(), "mine")

    def test_openai_key_is_only_used_for_openai(self) -> None:
        services = {
            "openai_image": config.get_openai_image_api_key,
            "openai_tts": config.get_openai_tts_api_key,
        }
        for service, getter in services.items():
            with self.subTest(service), patch.dict(os.environ, {"OPENAI_API_KEY": "from-env"}):
                self.write({"openai_api_key": "general"})
                self.assertEqual(getter(), "general")
                self.write({f"{service}_api_key": "own", "openai_api_key": "general"})
                self.assertEqual(getter(), "own")
                self.write({f"{service}_base_url": "http://localhost:1/v1", "openai_api_key": "g"})
                self.assertEqual(getter(), "")

    def test_shut_down_gemini_model_is_replaced(self) -> None:
        for configured, expected in {
            "gemini-3.1-flash-image-preview": "gemini-3.1-flash-image",
            "gemini-3-pro-image": "gemini-3-pro-image",
        }.items():
            self.write({"nanobanana2_model": configured})
            self.assertEqual(config.get_nanobanana2_model(), expected)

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


class SaveConfigTests(ConfigFolderTestCase):
    def read(self) -> dict:
        with open(os.path.join(self.root, "config.json"), encoding="utf-8") as handle:
            return json.load(handle)

    def test_values_are_merged(self) -> None:
        self.write(
            {
                "threads": 2,
                "mine": "kept",
                "email": {"username": "me", "password": "secret"},
                "post_bridge": None,
            }
        )

        config.save_config(
            {
                "threads": 4,
                "email.username": "Zoë",
                "email": {"smtp_port": 25},
                "post_bridge.account_ids": [1, 2],
                "verbose": None,
            }
        )

        expected = {
            "threads": 4,
            "mine": "kept",
            "email": {"username": "Zoë", "password": "secret", "smtp_port": 25},
            "post_bridge": {"account_ids": [1, 2]},
            "verbose": None,
        }
        self.assertEqual(self.read(), expected)
        self.assertEqual(list(self.read())[:4], ["threads", "mine", "email", "post_bridge"])
        # The cached config is updated as well, and None means the default
        self.assertEqual(config.get_threads(), 4)
        self.assertTrue(config.get_verbose())
        self.assertEqual(os.listdir(self.root).count("config.json"), 1)
        self.assertEqual(sorted(os.listdir(self.root)), [".mp", "config.json"])

    def test_invalid_file_is_not_overwritten(self) -> None:
        for content in (b'{"threads": 2,}', b"", b"[]", b"\xff"):
            with self.subTest(content):
                self.write(content)
                with self.assertRaises(config.ConfigError):
                    config.save_config({"threads": 4})
                with open(os.path.join(self.root, "config.json"), "rb") as handle:
                    self.assertEqual(handle.read(), content)

    def test_missing_file_is_not_created(self) -> None:
        with self.assertRaises(config.ConfigError):
            config.save_config({"threads": 4})
        self.assertFalse(os.path.exists(os.path.join(self.root, "config.json")))

    def test_values_that_are_not_json_change_nothing(self) -> None:
        self.write({"threads": 2})
        for value in (object(), float("nan")):
            with self.assertRaises((TypeError, ValueError)):
                config.save_config({"threads": value})
        self.assertEqual(self.read(), {"threads": 2})
        # The lock is free again
        config.save_config({"threads": 3})
        self.assertEqual(self.read(), {"threads": 3})

    def test_failed_write_keeps_the_file(self) -> None:
        self.write({"threads": 2})
        with patch.object(config.os, "replace", side_effect=OSError(28, "No space left")):
            with self.assertRaisesRegex(config.ConfigError, "No space left"):
                config.save_config({"threads": 4})
        self.assertEqual(self.read(), {"threads": 2})
        self.assertEqual(sorted(os.listdir(self.root)), [".mp", "config.json"])

    @unittest.skipIf(os.name == "nt", "needs POSIX permissions and links")
    def test_permissions_and_links_are_kept(self) -> None:
        self.write({"threads": 2})
        path = os.path.join(self.root, "config.json")
        target = os.path.join(self.root, "real.json")
        os.rename(path, target)
        os.chmod(target, 0o640)
        os.symlink(target, path)

        config.save_config({"threads": 4})

        self.assertTrue(os.path.islink(path))
        self.assertEqual(os.stat(target).st_mode & 0o777, 0o640)
        self.assertEqual(self.read(), {"threads": 4})

    def test_concurrent_writers_lose_nothing(self) -> None:
        self.write({"email": {"username": "me"}})
        code = (
            "import sys, threading; sys.path.insert(0, sys.argv[1]); import config\n"
            "config.ROOT_DIR = sys.argv[2]\n"
            "def save(thread):\n"
            "    for number in range(10):\n"
            "        config.save_config({f'values.{sys.argv[3]}-{thread}-{number}': number})\n"
            "threads = [threading.Thread(target=save, args=(name,)) for name in 'ab']\n"
            "[thread.start() for thread in threads]\n"
            "[thread.join() for thread in threads]\n"
        )
        writers = [
            subprocess.Popen([sys.executable, "-c", code, SRC_DIR, self.root, str(number)])
            for number in range(4)
        ]
        # Readers never see a half-written file
        while any(writer.poll() is None for writer in writers):
            self.assertEqual(config.get_email_credentials()["username"], "me")

        self.assertEqual([writer.returncode for writer in writers], [0] * 4)
        self.assertEqual(len(self.read()["values"]), 4 * 2 * 10)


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
