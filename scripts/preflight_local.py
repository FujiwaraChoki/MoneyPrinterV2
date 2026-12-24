#!/usr/bin/env python3
import configparser
import glob
import os
import sys

from importlib import metadata, util


ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REQUIRED_PYTHON = (3, 12)
REQUIRED_MODULES = [
    "assemblyai",
    "faster_whisper",
    "kittentts",
    "moviepy",
    "ollama",
    "PIL",
    "prettytable",
    "requests",
    "schedule",
    "selenium",
    "soundfile",
    "srt",
    "srt_equalizer",
    "termcolor",
]
REINSTALL_HINT = "Activate venv/ and run: pip install -r requirements.txt"


def ok(msg):
    print(f"[OK] {msg}")


def warn(msg):
    print(f"[WARN] {msg}")


def fail(msg):
    print(f"[FAIL] {msg}")


def get_firefox_dirs():
    """
    Gets the directories in which Firefox keeps its profiles.ini.

    Returns:
        dirs (list): The directories for macOS, Windows and Linux (regular, Snap, Flatpak)
    """
    home = os.path.expanduser("~")
    config_home = os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
    dirs = [
        os.path.join(home, "Library", "Application Support", "Firefox"),
        os.path.join(home, ".mozilla", "firefox"),
        os.path.join(config_home, "mozilla", "firefox"),
        os.path.join(home, "snap", "firefox", "common", ".mozilla", "firefox"),
        os.path.join(home, ".var", "app", "org.mozilla.firefox", ".mozilla", "firefox"),
        os.path.join(
            home, ".var", "app", "org.mozilla.firefox", "config", "mozilla", "firefox"
        ),
    ]
    if os.environ.get("APPDATA"):
        dirs.insert(0, os.path.join(os.environ["APPDATA"], "Mozilla", "Firefox"))
    return dirs


def find_firefox_profile():
    """
    Finds the profile that Firefox starts with.

    Returns:
        path (str): The path to the profile, or an empty string if there is none
    """
    for firefox_dir in get_firefox_dirs():
        candidates = []

        parser = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            parser.read(os.path.join(firefox_dir, "profiles.ini"), encoding="utf-8-sig")
        except (configparser.Error, UnicodeDecodeError):
            parser.clear()

        # The [Install...] section wins, "Default=1" is only used by old versions.
        for name in parser.sections():
            if name.startswith("Install"):
                candidates.append(parser[name].get("Default", ""))
        for name in parser.sections():
            if name.startswith("Profile") and parser[name].get("Default") == "1":
                candidates.append(parser[name].get("Path", ""))

        for pattern in ("*default-release*", "*default*"):
            for profiles_dir in (firefox_dir, os.path.join(firefox_dir, "Profiles")):
                candidates += sorted(
                    glob.glob(os.path.join(glob.escape(profiles_dir), pattern))
                )

        for candidate in candidates:
            path = os.path.join(firefox_dir, candidate)
            if candidate and os.path.isdir(path):
                return os.path.normpath(path)

    return ""


def check_python():
    """
    Checks the version of the running Python.

    Returns:
        supported (bool): True if it is the version that MPV2 needs
    """
    version = ".".join(str(part) for part in sys.version_info[:3])
    if sys.version_info[:2] == REQUIRED_PYTHON:
        ok(f"Python {version}")
        return True

    fail(
        f"This is Python {version}, but MPV2 needs Python 3.12. "
        "KittenTTS cannot be installed on Python 3.13 or newer."
    )
    if os.path.exists(os.path.join(ROOT_DIR, "venv", "bin", "python")):
        print("       Try: venv/bin/python scripts/preflight_local.py")
    print("       To create a new environment, install Python 3.12, delete venv/ and run:")
    print("       bash scripts/setup_local.sh")
    return False


def check_packages():
    """
    Checks that the requirements are installed, without importing them.

    Returns:
        installed (bool): True if everything is there
    """
    missing = [name for name in REQUIRED_MODULES if util.find_spec(name) is None]
    if missing:
        fail(f"Missing Python packages: {', '.join(missing)}. {REINSTALL_HINT}")
        return False

    moviepy_version = metadata.version("moviepy")
    if int(moviepy_version.split(".")[0]) < 2:
        fail(f"MoviePy {moviepy_version} is too old, version 2 is needed. {REINSTALL_HINT}")
        return False

    ok("Python packages are installed")
    return True


def check_firefox_profile(config):
    """
    Checks the default Firefox profile.

    Args:
        config (module): The config module

    Returns:
        None
    """
    profile = os.path.expanduser(config.get_firefox_profile_path())
    if profile and os.path.isdir(profile):
        ok(f"firefox_profile exists: {profile}")
        return

    if profile:
        warn(f"firefox_profile does not exist: {profile}")
    else:
        warn("firefox_profile is empty. Twitter/YouTube automation needs a Firefox profile.")

    detected = find_firefox_profile()
    if detected:
        print(f"       Found this one: {detected}")


def check_ollama(config):
    """
    Checks the Ollama server and the configured model.

    Args:
        config (module): The config module

    Returns:
        ready (bool): True if text can be generated
    """
    import requests

    base = config.get_ollama_base_url().rstrip("/")
    try:
        response = requests.get(f"{base}/api/tags", timeout=5)
        response.raise_for_status()
        models = [model["name"] for model in response.json().get("models") or []]
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as exc:
        fail(f"Ollama is not reachable at {base}: {exc}")
        return False

    if not models:
        fail(f"Ollama at {base} has no models. Pull one first, e.g. 'ollama pull llama3.2:3b'.")
        return False
    ok(f"Ollama models available: {', '.join(models[:10])}")

    model = config.get_ollama_model()
    if not model:
        ok("ollama_model is empty, MPV2 asks for a model when it starts")
    elif model not in models and f"{model}:latest" not in models:
        fail(f"ollama_model '{model}' is not installed. Run 'ollama pull {model}'.")
        return False

    return True


def check_image_api(config):
    """
    Checks the Nano Banana 2 (Gemini image API) settings.

    Args:
        config (module): The config module

    Returns:
        ready (bool): True if an API key is set
    """
    import requests

    base = config.get_nanobanana2_api_base_url().rstrip("/")
    try:
        requests.get(base, timeout=8)
        ok(f"Nano Banana 2 base URL reachable: {base}")
    except requests.RequestException as exc:
        warn(f"Nano Banana 2 base URL could not be reached: {exc}")

    if not config.get_nanobanana2_api_key():
        fail("nanobanana2_api_key is empty (and GEMINI_API_KEY is not set)")
        return False

    ok("nanobanana2_api_key is set")
    return True


def check_stt(config):
    """
    Checks the settings for subtitles.

    Args:
        config (module): The config module

    Returns:
        ready (bool): True if subtitles can be generated
    """
    provider = str(config.get_stt_provider()).lower()
    if provider not in ("local_whisper", "third_party_assemblyai"):
        fail(
            f"Unknown stt_provider '{provider}'. "
            "Use 'local_whisper' or 'third_party_assemblyai'."
        )
        return False

    if provider == "third_party_assemblyai" and not config.get_assemblyai_api_key():
        fail("stt_provider is third_party_assemblyai, but assembly_ai_api_key is empty")
        return False

    ok(f"stt_provider={provider}")
    return True


def main():
    # Nothing else can work without these, and importing would only hide the reason.
    if not check_python() or not check_packages():
        return 1

    sys.path.insert(0, os.path.join(ROOT_DIR, "src"))
    import config

    try:
        config.load_config()
    except config.ConfigError as exc:
        fail(str(exc))
        return 1

    check_firefox_profile(config)
    results = [check(config) for check in (check_ollama, check_image_api, check_stt)]

    print("")
    failures = results.count(False)
    if failures:
        print(f"Preflight completed with {failures} blocking issue(s).")
        return 1

    print("Preflight passed. Local setup looks ready.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
