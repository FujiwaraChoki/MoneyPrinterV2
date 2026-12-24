import copy
import os
import json
import srt
import srt_equalizer

from termcolor import colored

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Used for keys that are missing from config.json (or null).
# Keep in sync with config.example.json.
DEFAULTS = {
    "verbose": True,
    "firefox_profile": "",
    "headless": False,
    "ollama_base_url": "http://127.0.0.1:11434",
    "ollama_model": "",
    "twitter_language": "English",
    "nanobanana2_api_base_url": "https://generativelanguage.googleapis.com/v1beta",
    "nanobanana2_api_key": "",
    "nanobanana2_model": "gemini-3.1-flash-image-preview",
    "nanobanana2_aspect_ratio": "9:16",
    "threads": 2,
    "zip_url": "",
    "is_for_kids": False,
    "google_maps_scraper": "https://github.com/gosom/google-maps-scraper/archive/refs/tags/v0.9.7.zip",
    "email": {
        "smtp_server": "smtp.gmail.com",
        "smtp_port": 587,
        "username": "",
        "password": "",
    },
    "google_maps_scraper_niche": "",
    "scraper_timeout": 300,
    "outreach_message_subject": "I have a question...",
    "outreach_message_body_file": "outreach_message.html",
    "stt_provider": "local_whisper",
    "whisper_model": "base",
    "whisper_device": "auto",
    "whisper_compute_type": "int8",
    "assembly_ai_api_key": "",
    "tts_voice": "Jasper",
    "font": "bold_font.ttf",
    "script_sentence_length": 4,
}


class ConfigError(RuntimeError):
    """Raised when config.json is missing or cannot be used."""


_cached_config: dict | None = None
_cached_signature: tuple | None = None


def load_config() -> dict:
    """
    Loads config.json. The parsed file is cached until it changes on disk.

    Returns:
        config (dict): A copy of the configuration, exactly as written in the file

    Raises:
        ConfigError: If config.json is missing, unreadable or not valid
    """
    global _cached_config, _cached_signature

    path = os.path.join(ROOT_DIR, "config.json")

    try:
        stat = os.stat(path)
        signature = (path, stat.st_mtime_ns, stat.st_size, stat.st_ino)

        if _cached_config is None or signature != _cached_signature:
            # utf-8-sig also accepts the BOM that Windows editors like to add
            with open(path, "r", encoding="utf-8-sig") as file:
                parsed = json.load(file)

            if not isinstance(parsed, dict):
                raise ConfigError(
                    f"{path} must contain a JSON object ({{...}}). "
                    "See config.example.json for the expected format."
                )

            _cached_config = parsed
            _cached_signature = signature
    except FileNotFoundError as err:
        raise ConfigError(
            f"No config.json found at {path}. "
            "Copy config.example.json to config.json and fill in your values."
        ) from err
    except json.JSONDecodeError as err:
        hint = (
            " Backslashes in Windows paths must be doubled (C:\\\\Users\\\\...)."
            if "escape" in err.msg
            else ""
        )
        raise ConfigError(
            f"{path} is not valid JSON (line {err.lineno}, column {err.colno}: {err.msg})."
            f"{hint} See config.example.json for the expected format."
        ) from err
    except UnicodeDecodeError as err:
        raise ConfigError(
            f"{path} is not UTF-8 encoded. Save it as UTF-8, "
            "or start again from config.example.json."
        ) from err
    except OSError as err:
        raise ConfigError(
            f"Could not read {path}: {err.strerror}. "
            "It must be a readable copy of config.example.json."
        ) from err

    return copy.deepcopy(_cached_config)


def _get(key: str):
    """
    Gets a top-level config value, or its default when it is missing or null.

    Args:
        key (str): The config key, must exist in DEFAULTS

    Returns:
        value (Any): The configured value or the default
    """
    value = load_config().get(key)
    return value if value is not None else copy.deepcopy(DEFAULTS[key])


def assert_folder_structure() -> None:
    """
    Make sure that the nessecary folder structure is present.

    Returns:
        None
    """
    # Create the .mp folder
    mp_dir = os.path.join(ROOT_DIR, ".mp")
    if not os.path.exists(mp_dir):
        if get_verbose():
            print(colored(f"=> Creating .mp folder at {mp_dir}", "green"))
        os.makedirs(mp_dir, exist_ok=True)

def get_first_time_running() -> bool:
    """
    Checks if the program is running for the first time by checking if .mp folder exists.

    Returns:
        exists (bool): True if the program is running for the first time, False otherwise
    """
    return not os.path.exists(os.path.join(ROOT_DIR, ".mp"))

def get_email_credentials() -> dict:
    """
    Gets the email credentials from the config file.

    Returns:
        credentials (dict): The email credentials
    """
    defaults = DEFAULTS["email"]
    configured = _get("email")
    if not isinstance(configured, dict):
        configured = {}

    return {
        **defaults,
        **{key: value for key, value in configured.items() if value is not None},
    }

def get_verbose() -> bool:
    """
    Gets the verbose flag from the config file.

    Returns:
        verbose (bool): The verbose flag
    """
    return _get("verbose")

def get_firefox_profile_path() -> str:
    """
    Gets the path to the Firefox profile.

    Returns:
        path (str): The path to the Firefox profile
    """
    return _get("firefox_profile")

def get_headless() -> bool:
    """
    Gets the headless flag from the config file.

    Returns:
        headless (bool): The headless flag
    """
    return _get("headless")

def get_ollama_base_url() -> str:
    """
    Gets the Ollama base URL.

    Returns:
        url (str): The Ollama base URL
    """
    return _get("ollama_base_url")

def get_ollama_model() -> str:
    """
    Gets the Ollama model name from the config file.

    Returns:
        model (str): The Ollama model name, or empty string if not set.
    """
    return _get("ollama_model")

def get_twitter_language() -> str:
    """
    Gets the Twitter language from the config file.

    Returns:
        language (str): The Twitter language
    """
    return _get("twitter_language")

def get_nanobanana2_api_base_url() -> str:
    """
    Gets the Nano Banana 2 (Gemini image) API base URL.

    Returns:
        url (str): API base URL
    """
    return _get("nanobanana2_api_base_url")

def get_nanobanana2_api_key() -> str:
    """
    Gets the Nano Banana 2 API key.

    Returns:
        key (str): API key
    """
    return _get("nanobanana2_api_key") or os.environ.get("GEMINI_API_KEY", "")

def get_nanobanana2_model() -> str:
    """
    Gets the Nano Banana 2 model name.

    Returns:
        model (str): Model name
    """
    return _get("nanobanana2_model")

def get_nanobanana2_aspect_ratio() -> str:
    """
    Gets the aspect ratio for Nano Banana 2 image generation.

    Returns:
        ratio (str): Aspect ratio
    """
    return _get("nanobanana2_aspect_ratio")

def get_threads() -> int:
    """
    Gets the amount of threads to use for example when writing to a file with MoviePy.

    Returns:
        threads (int): Amount of threads
    """
    return _get("threads")

def get_zip_url() -> str:
    """
    Gets the URL to the zip file containing the songs.

    Returns:
        url (str): The URL to the zip file
    """
    return _get("zip_url")

def get_is_for_kids() -> bool:
    """
    Gets the is for kids flag from the config file.

    Returns:
        is_for_kids (bool): The is for kids flag
    """
    return _get("is_for_kids")

def get_google_maps_scraper_zip_url() -> str:
    """
    Gets the URL to the zip file containing the Google Maps scraper.

    Returns:
        url (str): The URL to the zip file
    """
    return _get("google_maps_scraper")

def get_google_maps_scraper_niche() -> str:
    """
    Gets the niche for the Google Maps scraper.

    Returns:
        niche (str): The niche
    """
    return _get("google_maps_scraper_niche")

def get_scraper_timeout() -> int:
    """
    Gets the timeout for the scraper.

    Returns:
        timeout (int): The timeout in seconds, 0 if configured as 0
    """
    return _get("scraper_timeout")

def get_outreach_message_subject() -> str:
    """
    Gets the outreach message subject.

    Returns:
        subject (str): The outreach message subject
    """
    return _get("outreach_message_subject")

def get_outreach_message_body_file() -> str:
    """
    Gets the outreach message body file.

    Returns:
        file (str): The outreach message body file
    """
    return _get("outreach_message_body_file")

def get_tts_voice() -> str:
    """
    Gets the TTS voice from the config file.

    Returns:
        voice (str): The TTS voice
    """
    return _get("tts_voice")

def get_assemblyai_api_key() -> str:
    """
    Gets the AssemblyAI API key.

    Returns:
        key (str): The AssemblyAI API key
    """
    return _get("assembly_ai_api_key")

def get_stt_provider() -> str:
    """
    Gets the configured STT provider.

    Returns:
        provider (str): The STT provider
    """
    return _get("stt_provider")

def get_whisper_model() -> str:
    """
    Gets the local Whisper model name.

    Returns:
        model (str): Whisper model name
    """
    return _get("whisper_model")

def get_whisper_device() -> str:
    """
    Gets the target device for Whisper inference.

    Returns:
        device (str): Whisper device
    """
    return _get("whisper_device")

def get_whisper_compute_type() -> str:
    """
    Gets the compute type for Whisper inference.

    Returns:
        compute_type (str): Whisper compute type
    """
    return _get("whisper_compute_type")

def equalize_subtitles(srt_path: str, max_chars: int = 10) -> None:
    """
    Equalizes the subtitles in a SRT file.

    Args:
        srt_path (str): The path to the SRT file
        max_chars (int): The maximum amount of characters in a subtitle

    Returns:
        None
    """
    # srt_equalizer's own file helpers reject every path outside the current
    # directory (cron starts elsewhere) and use the platform's default encoding.
    with open(srt_path, "r", encoding="utf-8") as file:
        subtitles = list(srt.parse(file.read()))

    equalized = []
    for subtitle in subtitles:
        equalized.extend(srt_equalizer.split_subtitle(subtitle, max_chars))

    with open(srt_path, "w", encoding="utf-8") as file:
        file.write(srt.compose(equalized))

def get_font() -> str:
    """
    Gets the font from the config file.

    Returns:
        font (str): The font
    """
    return _get("font")

def get_fonts_dir() -> str:
    """
    Gets the fonts directory.

    Returns:
        dir (str): The fonts directory
    """
    return os.path.join(ROOT_DIR, "fonts")

def get_script_sentence_length() -> int:
    """
    Gets the forced script's sentence length.
    In case there is no sentence length in config, returns 4 when none

    Returns:
        length (int): Length of script's sentence
    """
    return _get("script_sentence_length")

def get_post_bridge_config() -> dict:
    """
    Gets the Post Bridge configuration with safe defaults.

    Returns:
        config (dict): Sanitized Post Bridge configuration
    """
    defaults = {
        "enabled": False,
        "api_key": "",
        "platforms": ["tiktok", "instagram"],
        "account_ids": [],
        "auto_crosspost": False,
    }
    supported_platforms = {"tiktok", "instagram"}

    raw_config = load_config().get("post_bridge", {})
    if not isinstance(raw_config, dict):
        raw_config = {}

    raw_platforms = raw_config.get("platforms")
    normalized_platforms = []
    seen_platforms = set()

    if raw_platforms is None:
        normalized_platforms = defaults["platforms"].copy()
    elif isinstance(raw_platforms, list):
        for platform in raw_platforms:
            normalized_platform = str(platform).strip().lower()
            if (
                normalized_platform in supported_platforms
                and normalized_platform not in seen_platforms
            ):
                normalized_platforms.append(normalized_platform)
                seen_platforms.add(normalized_platform)
    else:
        normalized_platforms = []

    raw_account_ids = raw_config.get("account_ids", defaults["account_ids"])
    normalized_account_ids = []
    if isinstance(raw_account_ids, list):
        for account_id in raw_account_ids:
            try:
                normalized_account_ids.append(int(account_id))
            except (TypeError, ValueError):
                continue

    api_key = str(raw_config.get("api_key") or "").strip()
    if not api_key:
        api_key = os.environ.get("POST_BRIDGE_API_KEY", "").strip()

    return {
        "enabled": bool(raw_config.get("enabled", defaults["enabled"])),
        "api_key": api_key,
        "platforms": normalized_platforms,
        "account_ids": normalized_account_ids,
        "auto_crosspost": bool(
            raw_config.get("auto_crosspost", defaults["auto_crosspost"])
        ),
    }
