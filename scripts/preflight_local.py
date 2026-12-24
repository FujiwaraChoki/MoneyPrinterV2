#!/usr/bin/env python3
import configparser
import glob
import json
import os
import sys

from importlib import metadata, util


ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REQUIRED_PYTHON = (3, 12)
REQUIRED_MODULES = [
    "assemblyai",
    "edge_tts",
    "fastapi",
    "faster_whisper",
    "imageio_ffmpeg",
    "jsonschema",
    "jwt",
    "kittentts",
    "numpy",
    "ollama",
    "PIL",
    "prettytable",
    "requests",
    "selenium",
    "soundfile",
    "termcolor",
    "uvicorn",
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


def find_outdated_packages():
    """
    Compares the installed packages with requirements.txt.

    Returns:
        problems (list): For example "selenium 3.1 (needs >=4.25,<5)"
    """
    # Installed together with the requirements, but not part of Python itself
    from packaging.requirements import Requirement

    problems = []
    with open(os.path.join(ROOT_DIR, "requirements.txt"), encoding="utf-8") as file:
        lines = [line.strip() for line in file]

    for line in lines:
        if not line or line.startswith("#"):
            continue
        requirement = Requirement(line)
        version = metadata.version(requirement.name)
        if not requirement.specifier.contains(version, prereleases=True):
            problems.append(f"{requirement.name} {version} (needs {requirement.specifier})")
    return problems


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

    outdated = find_outdated_packages()
    if outdated:
        fail(f"Python packages in the wrong version: {', '.join(outdated)}. {REINSTALL_HINT}")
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
        warn("firefox_profile is empty. Only publishing on YouTube and X needs a Firefox profile.")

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
    except (requests.ConnectionError, requests.Timeout):
        fail(f"Ollama is not running at {base}. Start it, or set ollama_base_url in config.json.")
        return False
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as exc:
        fail(f"There is no Ollama at {base}: {exc}")
        return False

    if not models:
        fail(f"Ollama at {base} has no models. Pull one first, e.g. 'ollama pull llama3.2:3b'.")
        return False
    ok(f"Ollama models available: {', '.join(models[:10])}")

    model = config.get_ollama_model()
    if not model:
        if len(models) > 1:
            fail(
                "ollama_model is not configured, and only the menu asks for a model. Set it in "
                f"config.json to one of: {', '.join(models[:10])}."
            )
            return False
        ok(f"ollama_model is empty, the only model is used: {models[0]}")
    elif model not in models and f"{model}:latest" not in models:
        fail(f"ollama_model '{model}' is not installed. Run 'ollama pull {model}'.")
        return False

    return True


def check_llm(config):
    """
    Checks the configured LLM provider.

    Args:
        config (module): The config module

    Returns:
        ready (bool): True if text can be generated
    """
    provider = config.get_llm_provider()
    if provider == "ollama":
        return check_ollama(config)

    import api_client
    import llm_provider

    problem = llm_provider.check_llm_provider()
    if problem:
        fail(problem)
        return False

    try:
        models = llm_provider.list_models()
        if provider == "openrouter":
            # Its list of models is public, so that says nothing about the key
            url = f"{llm_provider.OPENROUTER_BASE_URL}/key"
            key = config.get_openrouter_api_key()
            api_client.send_request("GET", url, "OpenRouter", key, timeout=15, max_attempts=2)
    except (llm_provider.LLMError, api_client.ApiError) as exc:
        fail(f"llm_provider={provider} cannot be used. {exc}")
        return False

    model = config.get_llm_model() or models[0]
    ok(f"llm_provider={provider}, model {model}")
    if model not in models:
        warn(f"'{model}' is not in the list of models. Available: {', '.join(models[:10])}")
    return True


def check_images(config):
    """
    Checks the configured image provider, including its API key and model.

    Args:
        config (module): The config module

    Returns:
        ready (bool): True if images can be generated
    """
    import api_client
    import image_provider

    provider = config.get_image_provider()
    problem = image_provider.check_image_provider()
    if problem:
        fail(problem)
        return False

    headers, params = {}, {}
    if provider == "gemini":
        base = config.get_nanobanana2_api_base_url().rstrip("/")
        url = f"{base}/models/{config.get_nanobanana2_model()}"
        api_key = config.get_nanobanana2_api_key()
        headers["x-goog-api-key"] = api_key
    elif provider == "openai":
        base = config.get_openai_image_base_url()
        url = f"{base}/models/{config.get_openai_image_model()}"
        api_key = config.get_openai_image_api_key()
    else:
        url = f"{image_provider.PEXELS_BASE_URL}/search"
        api_key = config.get_pexels_api_key()
        headers["Authorization"] = api_key
        params = {"query": "nature", "per_page": 1}

    try:
        api_client.send_request(
            "GET",
            url,
            image_provider.PROVIDER_LABELS[provider],
            api_key,
            headers=headers,
            params=params,
            timeout=15,
            max_attempts=1,
        )
    except api_client.ApiError as exc:
        # Small servers do not always have a list of models
        has_no_model_list = provider == "openai" and base != config.OPENAI_BASE_URL
        if exc.is_permanent and exc.status != 429 and not (has_no_model_list and exc.status == 404):
            fail(f"image_provider={provider} cannot be used. {exc}")
            return False
        warn(f"image_provider={provider} could not be checked. {exc}")
        return True

    ok(f"image_provider={provider}")
    return True


def get_account_languages(config):
    """
    Gets the languages of the YouTube accounts.

    Args:
        config (module): The config module

    Returns:
        languages (list): The languages, only English if there are no accounts yet
    """
    try:
        path = os.path.join(config.ROOT_DIR, ".mp", "youtube.json")
        with open(path, "r", encoding="utf-8") as file:
            accounts = json.load(file)["accounts"]
        languages = {str(account.get("language") or "English") for account in accounts}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        languages = set()
    return sorted(languages) or ["English"]


def check_tts(config):
    """
    Checks the configured speech engine for the languages of the accounts.

    Args:
        config (module): The config module

    Returns:
        ready (bool): True if every account can get speech
    """
    from classes import Tts

    problems = set()
    for language in get_account_languages(config):
        problem = Tts.check_tts_provider(language)
        if problem:
            problems.add(problem)
        elif Tts.choose_tts_provider(language) == "kitten" and not Tts.is_english(language):
            warn(
                f"KittenTTS only speaks English, but there is an account in {language}. "
                "Set tts_provider to 'auto' or 'edge'."
            )

    for problem in sorted(problems):
        fail(problem)
    if problems:
        return False

    ok(f"tts_provider={config.get_tts_provider()}")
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
    results = []
    for check in (check_llm, check_images, check_tts, check_stt):
        try:
            results.append(check(config))
        except config.ConfigError as exc:
            fail(str(exc))
            results.append(False)

    print("")
    failures = results.count(False)
    if failures:
        print(f"Preflight completed with {failures} blocking issue(s).")
        return 1

    print("Preflight passed. Local setup looks ready.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
