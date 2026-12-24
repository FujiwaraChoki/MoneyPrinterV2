import json
import os
import sys
import pytest

from selenium.webdriver.common.driver_finder import DriverFinder
from selenium.webdriver.firefox.options import Options
from selenium.webdriver.firefox.service import Service

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import browser
import config
from browser import BrowserError, create_firefox, quit_browser


@pytest.fixture(autouse=True)
def headless_config(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()
    (root / "config.json").write_text(json.dumps({"headless": True, "verbose": False}))
    monkeypatch.setattr(config, "ROOT_DIR", str(root))


@pytest.fixture
def profile(tmp_path):
    path = tmp_path / "profile"
    path.mkdir()
    return path


def test_starts_firefox_with_the_given_profile_and_blocks_a_second_start(profile):
    # Issue #90: Firefox exits with "Process unexpectedly closed with status 0"
    firefox = create_firefox(str(profile))
    try:
        assert firefox.capabilities["moz:headless"] is True
        assert os.path.samefile(firefox.capabilities["moz:profile"], profile)
        firefox.get("data:text/html,<title>works</title>")
        assert firefox.title == "works"

        with pytest.raises(BrowserError, match="in use by a running Firefox"):
            create_firefox(str(profile))
    finally:
        quit_browser(firefox)

    # The lock files are still there, but must not count as "in use"
    assert (profile / "prefs.js").exists()
    again = create_firefox(f'"{profile}"')
    pid = again.service.process.pid
    os.kill(again.capabilities["moz:processID"], 9)

    quit_browser(again)
    quit_browser(again)
    quit_browser(None)
    assert not os.path.exists(f"/proc/{pid}") or again.service.process.poll() is not None


@pytest.mark.parametrize("path", ["", "   ", None])
def test_empty_profile_path(path):
    with pytest.raises(BrowserError, match="No Firefox profile is set"):
        create_firefox(path)


def test_missing_profile(tmp_path):
    # Issue #84: geckodriver only says "Failed to set preferences: unknown error"
    with pytest.raises(BrowserError, match="does not exist"):
        create_firefox(str(tmp_path / "missing"))


def test_folder_of_all_profiles_is_rejected(profile):
    (profile / "profiles.ini").write_text("[Profile0]\n")
    with pytest.raises(BrowserError, match="not a profile"):
        create_firefox(str(profile))


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs file permissions")
def test_read_only_profile(profile):
    profile.chmod(0o500)
    try:
        with pytest.raises(BrowserError, match="not writable"):
            create_firefox(str(profile))
    finally:
        profile.chmod(0o700)


def test_missing_firefox(profile, tmp_path, monkeypatch):
    # An empty Selenium cache without network is a machine without Firefox
    monkeypatch.setenv("SE_CACHE_PATH", str(tmp_path / "cache"))
    monkeypatch.setenv("SE_OFFLINE", "true")
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(BrowserError, match="Install Firefox"):
        create_firefox(str(profile))


def test_wrapper_script_as_firefox(profile, tmp_path, monkeypatch):
    # Issue #111: "binary is not a Firefox executable"
    fake = tmp_path / "firefox"
    fake.write_text("#!/bin/sh\necho 'Command firefox requires the firefox snap'\n")
    fake.chmod(0o755)
    driver = DriverFinder(Service(), Options()).get_driver_path()
    monkeypatch.setenv("SE_GECKODRIVER", driver)
    monkeypatch.setattr(browser, "_find_snap_firefox", lambda: str(fake))
    with pytest.raises(BrowserError, match="cannot be automated"):
        create_firefox(str(profile))


def test_snap_firefox_is_used_only_if_nothing_else_is_installed(tmp_path, monkeypatch):
    snap = tmp_path / "snap-firefox"
    launcher = tmp_path / "bin" / "firefox"
    launcher.parent.mkdir()
    monkeypatch.setattr(browser, "SNAP_FIREFOX_BINARY", str(snap))
    monkeypatch.setenv("PATH", str(launcher.parent))

    assert browser._find_snap_firefox() is None

    snap.write_text("")
    assert browser._find_snap_firefox() == str(snap)

    launcher.write_text("#!/bin/sh\nexec /snap/bin/firefox \"$@\"\n")
    launcher.chmod(0o755)
    assert browser._find_snap_firefox() == str(snap)

    launcher.write_text("#!/bin/sh\nexec /usr/lib/firefox/firefox \"$@\"\n")
    assert browser._find_snap_firefox() is None
