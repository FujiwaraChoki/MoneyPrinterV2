import copy
import os
import json
import tempfile
import threading
import time

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator

from termcolor import colored

from locks import ProcessLock

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Used for keys that are missing from config.json (or null).
# Keep in sync with config.example.json.
DEFAULTS = {
    "verbose": True,
    "firefox_profile": "",
    "headless": False,
    "llm_provider": "ollama",
    "ollama_base_url": "http://127.0.0.1:11434",
    "ollama_model": "",
    "chatgpt_model": "",
    "openai_api_key": "",
    "openai_model": "gpt-6-luna",
    "openrouter_api_key": "",
    "openrouter_model": "openai/gpt-6-luna",
    "groq_api_key": "",
    "groq_model": "openai/gpt-oss-120b",
    "custom_llm_base_url": "",
    "custom_llm_api_key": "",
    "custom_llm_model": "",
    "twitter_language": "English",
    "image_provider": "gemini",
    "nanobanana2_api_base_url": "https://generativelanguage.googleapis.com/v1beta",
    "nanobanana2_api_key": "",
    "nanobanana2_model": "gemini-3.1-flash-image",
    "nanobanana2_aspect_ratio": "9:16",
    "openai_image_base_url": "https://api.openai.com/v1",
    "openai_image_api_key": "",
    "openai_image_model": "gpt-image-2.6-flare",
    "openai_image_size": "1008x1792",
    "pexels_api_key": "",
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
    "outreach_max_emails": 50,
    "outreach_email_pause": 10,
    "stt_provider": "local_whisper",
    "whisper_model": "base",
    "whisper_device": "auto",
    "whisper_compute_type": "int8",
    "assembly_ai_api_key": "",
    "tts_provider": "kitten",
    "tts_voice": "Jasper",
    "edge_tts_voice": "",
    "openai_tts_base_url": "https://api.openai.com/v1",
    "openai_tts_api_key": "",
    "openai_tts_model": "",
    "openai_tts_voice": "alloy",
    "caption_style": "bold",
    "font": "bold_font.ttf",
    "script_sentence_length": 4,
    "youtube_visibility": "unlisted",
    "dashboard_password": "",
}

OPENAI_BASE_URL = "https://api.openai.com/v1"

# Values that must not be shown or logged, as paths into config.json.
SECRET_KEYS = [
    "openai_api_key",
    "openrouter_api_key",
    "groq_api_key",
    "custom_llm_api_key",
    "nanobanana2_api_key",
    "openai_image_api_key",
    "pexels_api_key",
    "openai_tts_api_key",
    "assembly_ai_api_key",
    "email.password",
    "post_bridge.api_key",
    "dashboard_password",
]

# The keys of the operator of a hosted version. Other names than on a local installation, so
# that a key is never shared with the users by accident.
INCLUDED_KEY_VARIABLES = {
    "openrouter_api_key": "MPV2_OPENROUTER_API_KEY",
    "pexels_api_key": "MPV2_PEXELS_API_KEY",
}
MODEL_VARIABLE = "MPV2_OPENROUTER_MODEL"

LLM_PROVIDERS = ("ollama", "chatgpt", "openai", "openrouter", "groq", "custom")
IMAGE_PROVIDERS = ("gemini", "openai", "pexels")
TTS_PROVIDERS = ("kitten", "edge", "openai", "auto")
YOUTUBE_VISIBILITIES = ("unlisted", "private", "public")

# Google shut the preview down, but it is still in many config files
RENAMED_GEMINI_MODELS = {"gemini-3.1-flash-image-preview": "gemini-3.1-flash-image"}


class ConfigError(RuntimeError):
    """Raised when config.json is missing or cannot be used."""


# The signature of config.json and its parsed content. Always replaced as a whole,
# several threads may load the config at the same time.
_cache: tuple[tuple, dict] | None = None

_save_lock = threading.Lock()

# The folder of the user a request of the hosted version belongs to, see src/hosted/
_data_dir: ContextVar[str] = ContextVar("data_dir", default="")


def is_hosted() -> bool:
    """
    Checks if this is the hosted version, which many people use. It has no Firefox, and
    nobody may choose what the server connects to.

    Returns:
        is_hosted (bool): True if MPV2_HOSTED is 1
    """
    return os.environ.get("MPV2_HOSTED") == "1"


def get_included_services() -> dict[str, str]:
    """
    Gets what the operator of a hosted version pays for all users: the texts from OpenRouter
    and the photos from Pexels. Nobody has to enter a key then.

    Returns:
        values (dict[str, str]): Config values that apply instead of those of the user,
            empty if everybody brings their own keys
    """
    if not is_hosted():
        return {}
    keys = {key: os.environ.get(name, "").strip() for key, name in INCLUDED_KEY_VARIABLES.items()}
    if not all(keys.values()):
        return {}
    model = os.environ.get(MODEL_VARIABLE, "").strip()
    return {
        **dict.fromkeys(SECRET_KEYS, ""),
        **keys,
        "llm_provider": "openrouter",
        "openrouter_model": model or DEFAULTS["openrouter_model"],
        "image_provider": "pexels",
        "stt_provider": "local_whisper",
    }


def get_data_dir() -> str:
    """
    Gets the folder with config.json, .mp, output and Songs.

    Returns:
        path (str): The project folder. In the hosted version the one of the current user.

    Raises:
        ConfigError: If there is no current user in the hosted version. Files of all users
            must never end up in one folder.
    """
    path = _data_dir.get() or os.environ.get("MPV2_DATA_DIR", "")
    if path:
        return path
    if is_hosted():
        raise ConfigError("No user is selected.")
    return ROOT_DIR


@contextmanager
def use_data_dir(path: str) -> Iterator[None]:
    """
    Works with the files of one user of the hosted version. Only applies to the current
    thread or request.

    Args:
        path (str): The folder of the user

    Returns:
        None
    """
    token = _data_dir.set(path)
    try:
        yield
    finally:
        _data_dir.reset(token)


def load_config() -> dict:
    """
    Loads config.json. The parsed file is cached until it changes on disk.

    Returns:
        config (dict): A copy of the configuration, exactly as written in the file

    Raises:
        ConfigError: If config.json is missing, unreadable or not valid
    """
    global _cache

    path = os.path.join(get_data_dir(), "config.json")

    try:
        stat = os.stat(path)
        signature = (path, stat.st_mtime_ns, stat.st_size, stat.st_ino)

        cached = _cache
        if cached is None or signature != cached[0]:
            # utf-8-sig also accepts the BOM that Windows editors like to add
            with open(path, "r", encoding="utf-8-sig") as file:
                parsed = json.load(file)

            if not isinstance(parsed, dict):
                raise ConfigError(
                    f"{path} must contain a JSON object ({{...}}). "
                    "See config.example.json for the expected format."
                )

            cached = (signature, parsed)
            _cache = cached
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

    return copy.deepcopy(cached[1])


def _merge(target: dict, updates: dict) -> None:
    """
    Merges updates into a config. Objects are merged key by key, everything else is
    replaced.

    Args:
        target (dict): The config, changed in place
        updates (dict): Nested keys, or paths like "email.password"

    Returns:
        None
    """
    for path, value in updates.items():
        *parents, key = path.split(".")
        section = target
        for parent in parents:
            if not isinstance(section.get(parent), dict):
                section[parent] = {}
            section = section[parent]

        if isinstance(value, dict):
            if not isinstance(section.get(key), dict):
                section[key] = {}
            _merge(section[key], value)
        else:
            section[key] = value


def _replace_file(path: str, content: str) -> None:
    """
    Replaces a file atomically. It keeps its permissions, config.json contains secrets.

    Args:
        path (str): The path to an existing file
        content (str): The new content

    Returns:
        None
    """
    # mkstemp creates files that only the current user can read
    descriptor, temp_path = tempfile.mkstemp(
        prefix=f"{os.path.basename(path)}.", suffix=".tmp", dir=os.path.dirname(path)
    )
    try:
        with open(descriptor, "w", encoding="utf-8") as file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        os.chmod(temp_path, os.stat(path).st_mode & 0o777)

        for attempt in range(20):
            try:
                os.replace(temp_path, path)
                return
            except PermissionError:
                # Windows refuses this while another process is reading the file
                if os.name != "nt" or attempt == 19:
                    raise
                time.sleep(0.05)
    except BaseException:
        if os.path.exists(temp_path):
            os.remove(temp_path)
        raise


def save_config(updates: dict) -> None:
    """
    Changes values in config.json. Everything else in the file is kept, also when
    several threads or processes save at the same time.

    Args:
        updates (dict): The new values, nested ({"email": {"username": "me"}}) or as
            paths ({"email.username": "me"}). None resets a value to its default.

    Returns:
        None

    Raises:
        ConfigError: If config.json is missing or invalid (it is not changed then), or
            cannot be written
    """
    process_lock = ProcessLock(os.path.join(get_data_dir(), ".mp", "config.json.lock"))

    try:
        with _save_lock:
            process_lock.acquire()
            try:
                config = load_config()
                _merge(config, updates)
                content = json.dumps(config, indent=2, ensure_ascii=False, allow_nan=False)
                # config.json may be a link, which has to stay one
                path = os.path.realpath(os.path.join(get_data_dir(), "config.json"))
                _replace_file(path, f"{content}\n")
            finally:
                process_lock.release()
    except OSError as err:
        raise ConfigError(
            f"Could not save the settings to config.json in {get_data_dir()}: {err.strerror}"
        ) from err


def _get(key: str):
    """
    Gets a top-level config value, or its default when it is missing or null.

    Args:
        key (str): The config key, must exist in DEFAULTS

    Returns:
        value (Any): The configured value or the default
    """
    included = get_included_services()
    if key in included:
        return included[key]
    value = load_config().get(key)
    if included and key == "tts_provider" and value == "openai":
        # Chosen when users still had their own keys
        return "auto"
    return value if value is not None else copy.deepcopy(DEFAULTS[key])


def _get_text(key: str) -> str:
    """
    Gets a text without surrounding spaces.

    Args:
        key (str): The config key, must exist in DEFAULTS

    Returns:
        text (str): The configured text. If it is empty, the default.
    """
    return str(_get(key)).strip() or DEFAULTS[key]


def _get_choice(key: str, choices: tuple[str, ...]) -> str:
    """
    Gets a value that must be one of several options.

    Args:
        key (str): The config key, must exist in DEFAULTS
        choices (tuple[str, ...]): The options, in lower case

    Returns:
        choice (str): The selected option

    Raises:
        ConfigError: If another value is configured
    """
    choice = _get_text(key).lower()
    if choice not in choices:
        raise ConfigError(
            f"Unknown {key} '{choice}' in config.json. Use one of: {', '.join(choices)}. "
            "See config.example.json."
        )
    return choice


def _get_api_key(key: str, *variables: str) -> str:
    """
    Gets an API key from the config file, otherwise from the environment.

    Args:
        key (str): The config key, must exist in DEFAULTS
        variables (str): The environment variables to try

    Returns:
        api_key (str): The API key, empty if there is none
    """
    if is_hosted():
        # Never a key of the operator by accident, see get_included_services()
        variables = ()
    candidates = [str(_get(key)), *(os.environ.get(name, "") for name in variables)]
    return next((value.strip() for value in candidates if value.strip()), "")


def _get_openai_service_key(key: str, base_url: str) -> str:
    """
    Gets the API key for an OpenAI-compatible service. The general OpenAI key is only
    used for OpenAI itself and never sent to another server.

    Args:
        key (str): The config key of the service, must exist in DEFAULTS
        base_url (str): The base URL of the service

    Returns:
        api_key (str): The API key, empty if there is none
    """
    configured = _get_api_key(key)
    if not configured and base_url == OPENAI_BASE_URL:
        return get_openai_api_key()
    return configured


def assert_folder_structure() -> None:
    """
    Make sure that the nessecary folder structure is present.

    Returns:
        None
    """
    # Create the .mp folder
    mp_dir = os.path.join(get_data_dir(), ".mp")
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
    return not os.path.exists(os.path.join(get_data_dir(), ".mp"))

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

def get_llm_provider() -> str:
    """
    Gets the service that generates texts.

    Returns:
        provider (str): One of LLM_PROVIDERS

    Raises:
        ConfigError: If the value is unknown
    """
    return _get_choice("llm_provider", LLM_PROVIDERS)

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

def get_chatgpt_model() -> str:
    """
    Gets the model that generates texts with the ChatGPT plan of the user.

    Returns:
        model (str): Model name, empty to use the one that ChatGPT lists first
    """
    return _get_text("chatgpt_model")

def get_openai_api_key() -> str:
    """
    Gets the OpenAI API key.

    Returns:
        key (str): The API key
    """
    return _get_api_key("openai_api_key", "OPENAI_API_KEY")

def get_openai_model() -> str:
    """
    Gets the OpenAI model that generates texts.

    Returns:
        model (str): Model name
    """
    return _get_text("openai_model")

def get_openrouter_api_key() -> str:
    """
    Gets the OpenRouter API key.

    Returns:
        key (str): The API key
    """
    return _get_api_key("openrouter_api_key", "OPENROUTER_API_KEY")

def get_openrouter_model() -> str:
    """
    Gets the OpenRouter model that generates texts.

    Returns:
        model (str): Model name, e.g. openai/gpt-6-luna
    """
    return _get_text("openrouter_model")

def get_groq_api_key() -> str:
    """
    Gets the Groq API key.

    Returns:
        key (str): The API key
    """
    return _get_api_key("groq_api_key", "GROQ_API_KEY")

def get_groq_model() -> str:
    """
    Gets the Groq model that generates texts.

    Returns:
        model (str): Model name
    """
    return _get_text("groq_model")

def get_custom_llm_base_url() -> str:
    """
    Gets the base URL of the custom OpenAI-compatible server.

    Returns:
        url (str): The URL that ends before /chat/completions, empty if not set
    """
    return _get_text("custom_llm_base_url").rstrip("/")

def get_custom_llm_api_key() -> str:
    """
    Gets the API key for the custom OpenAI-compatible server.

    Returns:
        key (str): The API key, empty if the server does not need one
    """
    return _get_api_key("custom_llm_api_key")

def get_custom_llm_model() -> str:
    """
    Gets the model on the custom OpenAI-compatible server.

    Returns:
        model (str): Model name, empty if not set
    """
    return _get_text("custom_llm_model")

def get_llm_model() -> str:
    """
    Gets the model of the configured LLM provider.

    Returns:
        model (str): Model name, empty if not set

    Raises:
        ConfigError: If the provider is unknown
    """
    return {
        "ollama": get_ollama_model,
        "chatgpt": get_chatgpt_model,
        "openai": get_openai_model,
        "openrouter": get_openrouter_model,
        "groq": get_groq_model,
        "custom": get_custom_llm_model,
    }[get_llm_provider()]()

def get_twitter_language() -> str:
    """
    Gets the Twitter language from the config file.

    Returns:
        language (str): The Twitter language
    """
    return _get("twitter_language")

def get_image_provider() -> str:
    """
    Gets the service that provides the images.

    Returns:
        provider (str): One of IMAGE_PROVIDERS

    Raises:
        ConfigError: If the value is unknown
    """
    return _get_choice("image_provider", IMAGE_PROVIDERS)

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
    return _get_api_key("nanobanana2_api_key", "GEMINI_API_KEY")

def get_nanobanana2_model() -> str:
    """
    Gets the Nano Banana 2 model name.

    Returns:
        model (str): Model name
    """
    model = _get_text("nanobanana2_model")
    return RENAMED_GEMINI_MODELS.get(model, model)

def get_nanobanana2_aspect_ratio() -> str:
    """
    Gets the aspect ratio for Nano Banana 2 image generation.

    Returns:
        ratio (str): Aspect ratio
    """
    return _get("nanobanana2_aspect_ratio")

def get_openai_image_base_url() -> str:
    """
    Gets the base URL of the OpenAI-compatible image API.

    Returns:
        url (str): The URL that ends before /images/generations
    """
    return _get_text("openai_image_base_url").rstrip("/")

def get_openai_image_api_key() -> str:
    """
    Gets the API key for the OpenAI-compatible image API.

    Returns:
        key (str): The API key, for OpenAI itself also the general one
    """
    return _get_openai_service_key("openai_image_api_key", get_openai_image_base_url())

def get_openai_image_model() -> str:
    """
    Gets the model of the OpenAI-compatible image API.

    Returns:
        model (str): Model name
    """
    return _get_text("openai_image_model")

def get_openai_image_size() -> str:
    """
    Gets the size that the OpenAI-compatible image API is asked for.

    Returns:
        size (str): Width and height, e.g. 1008x1792
    """
    return _get_text("openai_image_size")

def get_pexels_api_key() -> str:
    """
    Gets the Pexels API key.

    Returns:
        key (str): The API key
    """
    return _get_api_key("pexels_api_key", "PEXELS_API_KEY")

def get_threads() -> int:
    """
    Gets the amount of threads that encode a video.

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

def get_outreach_max_emails() -> int:
    """
    Gets how many emails one outreach run may send.

    Returns:
        count (int): The number of emails
    """
    return _get("outreach_max_emails")

def get_outreach_email_pause() -> float:
    """
    Gets the pause between two outreach emails.

    Returns:
        seconds (float): The pause in seconds
    """
    return _get("outreach_email_pause")

def get_tts_provider() -> str:
    """
    Gets the engine that speaks the scripts.

    Returns:
        provider (str): One of TTS_PROVIDERS

    Raises:
        ConfigError: If the value is unknown
    """
    return _get_choice("tts_provider", TTS_PROVIDERS)

def get_tts_voice() -> str:
    """
    Gets the KittenTTS voice from the config file.

    Returns:
        voice (str): The TTS voice
    """
    return _get("tts_voice")

def get_edge_tts_voice() -> str:
    """
    Gets the Edge voice.

    Returns:
        voice (str): Voice name, empty to choose one that fits the language
    """
    return _get_text("edge_tts_voice")

def get_openai_tts_base_url() -> str:
    """
    Gets the base URL of the OpenAI-compatible speech API.

    Returns:
        url (str): The URL that ends before /audio/speech
    """
    return _get_text("openai_tts_base_url").rstrip("/")

def get_openai_tts_api_key() -> str:
    """
    Gets the API key for the OpenAI-compatible speech API.

    Returns:
        key (str): The API key, for OpenAI itself also the general one
    """
    return _get_openai_service_key("openai_tts_api_key", get_openai_tts_base_url())

def get_openai_tts_model() -> str:
    """
    Gets the model of the OpenAI-compatible speech API.

    Returns:
        model (str): Model name, empty if not set
    """
    return _get_text("openai_tts_model")

def get_openai_tts_voice() -> str:
    """
    Gets the voice of the OpenAI-compatible speech API.

    Returns:
        voice (str): Voice name
    """
    return _get_text("openai_tts_voice")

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

def get_font() -> str:
    """
    Gets the font from the config file.

    Returns:
        font (str): The font
    """
    return _get("font")

def get_caption_style() -> str:
    """
    Gets the look of the captions in a Short.

    Returns:
        style (str): The name of a preset in video.CAPTION_PRESETS, or "none"
    """
    return _get_text("caption_style").lower()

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

def get_youtube_visibility() -> str:
    """
    Gets who can see an uploaded video.

    Returns:
        visibility (str): One of YOUTUBE_VISIBILITIES

    Raises:
        ConfigError: If the value is unknown
    """
    return _get_choice("youtube_visibility", YOUTUBE_VISIBILITIES)

def get_dashboard_password() -> str:
    """
    Gets the password of the dashboard.

    Returns:
        password (str): The password, empty if none is set
    """
    return str(_get("dashboard_password"))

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
