import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch


ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")

if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import cache
import config


class CacheTests(unittest.TestCase):
    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.root = temp_dir.name
        self.mp_dir = os.path.join(self.root, ".mp")

        root_patch = patch.object(config, "ROOT_DIR", self.root)
        root_patch.start()
        self.addCleanup(root_patch.stop)

    def write_raw(self, name: str, content: bytes) -> str:
        os.makedirs(self.mp_dir, exist_ok=True)
        path = os.path.join(self.mp_dir, name)
        with open(path, "wb") as handle:
            handle.write(content)
        return path

    def corrupt_files(self, name: str) -> list[str]:
        return [
            entry
            for entry in sorted(os.listdir(self.mp_dir))
            if entry.startswith(f"{name}.corrupt-")
        ]

    def test_works_without_the_mp_directory(self) -> None:
        self.assertEqual(cache.get_accounts("youtube"), [])
        self.assertEqual(cache.get_products(), [])

        cache.add_account("youtube", {"id": "a"})
        self.assertEqual(cache.get_accounts("youtube"), [{"id": "a"}])

    def test_accounts_roundtrip(self) -> None:
        cache.add_account("twitter", {"id": "a", "topic": "Zürich 🚀"})
        cache.add_account("twitter", {"id": "b"})

        self.assertEqual(cache.get_account("twitter", "a")["topic"], "Zürich 🚀")
        self.assertIsNone(cache.get_account("twitter", "missing"))
        self.assertEqual(cache.get_accounts("youtube"), [])

        cache.remove_account("twitter", "a")
        self.assertEqual(cache.get_accounts("twitter"), [{"id": "b"}])

    def test_unknown_provider(self) -> None:
        with self.assertRaises(ValueError):
            cache.get_accounts("myspace")

    def test_update_account(self) -> None:
        cache.add_account("youtube", {"id": "a", "videos": []})
        cache.add_account("youtube", {"id": "b", "videos": []})

        cache.update_account("youtube", "b", lambda acc: acc["videos"].append("v"))

        self.assertEqual(cache.get_account("youtube", "a")["videos"], [])
        self.assertEqual(cache.get_account("youtube", "b")["videos"], ["v"])
        with self.assertRaises(KeyError):
            cache.update_account("youtube", "missing", lambda acc: None)

    def test_update_account_can_read_the_cache_while_changing_it(self) -> None:
        cache.add_account("youtube", {"id": "a"})

        cache.update_account(
            "youtube", "a", lambda acc: acc.update(n=len(cache.get_accounts("youtube")))
        )

        self.assertEqual(cache.get_account("youtube", "a")["n"], 1)

    def test_failed_write_keeps_the_old_content(self) -> None:
        cache.add_account("youtube", {"id": "a"})

        with self.assertRaises(TypeError):
            cache.add_account("youtube", {"id": "b", "bad": object()})
        with self.assertRaises(RuntimeError):

            def mutate(account: dict) -> None:
                account["half"] = "done"
                raise RuntimeError("stop")

            cache.update_account("youtube", "a", mutate)

        self.assertEqual(cache.get_accounts("youtube"), [{"id": "a"}])
        self.assertEqual(self.corrupt_files("youtube.json"), [])

    def test_crash_while_writing_keeps_the_old_content(self) -> None:
        cache.add_account("youtube", {"id": "a"})

        with patch.object(cache.os, "replace", side_effect=OSError("power loss")):
            with self.assertRaises(OSError):
                cache.add_account("youtube", {"id": "b"})

        self.assertEqual(cache.get_accounts("youtube"), [{"id": "a"}])

    def test_corrupt_files_are_kept_and_replaced(self) -> None:
        broken = {
            "partial write": b'{"accounts": [{"id": "a"',
            "empty": b"",
            "not text": b"\xff\xfe\x00\x81",
            "wrong type": b'["a"]',
            "wrong list type": b'{"accounts": "a"}',
        }

        for number, (name, content) in enumerate(broken.items(), start=1):
            with self.subTest(name), patch.object(cache, "warning") as warning:
                self.write_raw("youtube.json", content)

                self.assertEqual(cache.get_accounts("youtube"), [])
                warning.assert_called_once()

                # Several backups within one second must not overwrite each other
                backups = self.corrupt_files("youtube.json")
                self.assertEqual(len(backups), number)
                self.assertIn(content, [self.read_raw(backup) for backup in backups])

                cache.add_account("youtube", {"id": "new"})
                self.assertEqual(cache.get_accounts("youtube"), [{"id": "new"}])

    def read_raw(self, name: str) -> bytes:
        with open(os.path.join(self.mp_dir, name), "rb") as handle:
            return handle.read()

    def test_corrupt_products_are_kept(self) -> None:
        self.write_raw("afm.json", b'{"products": [')

        cache.add_product({"id": "p"})

        self.assertEqual(cache.get_products(), [{"id": "p"}])
        self.assertEqual(len(self.corrupt_files("afm.json")), 1)

    def test_empty_but_valid_files_are_not_corrupt(self) -> None:
        for content in (b"null", b"{}"):
            with self.subTest(content):
                self.write_raw("afm.json", content)
                self.assertEqual(cache.get_products(), [])
                self.assertEqual(self.corrupt_files("afm.json"), [])

    def test_unknown_keys_in_the_file_survive_a_write(self) -> None:
        self.write_raw("youtube.json", b'{"version": 2, "accounts": []}')

        cache.add_account("youtube", {"id": "a"})

        self.assertEqual(json.loads(self.read_raw("youtube.json"))["version"], 2)

    def test_processes_do_not_lose_each_others_writes(self) -> None:
        cache.add_account("youtube", {"id": "shared", "count": 0})
        script = """
import sys
sys.path.insert(0, sys.argv[1])
import cache
import config
config.ROOT_DIR = sys.argv[2]

def increase(account):
    account["count"] += 1

for number in range(25):
    cache.add_account("youtube", {"id": f"{sys.argv[3]}-{number}"})
    cache.update_account("youtube", "shared", increase)
    assert cache.get_account("youtube", "shared")
"""
        processes = [
            subprocess.Popen([sys.executable, "-c", script, SRC_DIR, self.root, str(number)])
            for number in range(4)
        ]
        for process in processes:
            self.assertEqual(process.wait(timeout=60), 0)

        self.assertEqual(cache.get_account("youtube", "shared")["count"], 100)
        self.assertEqual(len(cache.get_accounts("youtube")), 101)
        self.assertEqual(self.corrupt_files("youtube.json"), [])

    def test_threads_do_not_lose_each_others_writes(self) -> None:
        def add(prefix: int) -> None:
            for number in range(20):
                cache.add_product({"id": f"{prefix}-{number}"})

        threads = [threading.Thread(target=add, args=(prefix,)) for prefix in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(len(cache.get_products()), 80)


if __name__ == "__main__":
    unittest.main()
