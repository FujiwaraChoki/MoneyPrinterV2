"""
The settings page: which keys of config.json it shows, how they are grouped and checked.

Secrets only travel in one direction. The page learns whether one is set, never its value.
"""
import math
import os
import re
import subprocess
import sys

from dataclasses import dataclass, field
from urllib.parse import urlsplit

import config

from config import ConfigError, load_config, save_config
from web import account_forms
from web.security import MIN_PASSWORD_LENGTH

PREFLIGHT_SCRIPT = os.path.join(config.ROOT_DIR, "scripts", "preflight_local.py")
PREFLIGHT_TIMEOUT = 90

PASSWORD_KEY = "dashboard_password"

# Defaults of keys that config.DEFAULTS does not contain, see config.get_post_bridge_config()
EXTRA_DEFAULTS = {
    "post_bridge": {
        "enabled": False,
        "api_key": "",
        "platforms": ["tiktok", "instagram"],
        "account_ids": [],
        "auto_crosspost": False,
    },
}

# These name a file or a program to download and build, which nobody should be able to
# change over the network. They can only be changed in config.json.
HIDDEN_KEYS = ("google_maps_scraper", "outreach_message_body_file")

# Used if a secret is missing in config.json, see config.py
ENVIRONMENT_VARIABLES = {
    "openai_api_key": "OPENAI_API_KEY",
    "openrouter_api_key": "OPENROUTER_API_KEY",
    "groq_api_key": "GROQ_API_KEY",
    "nanobanana2_api_key": "GEMINI_API_KEY",
    "pexels_api_key": "PEXELS_API_KEY",
    "post_bridge.api_key": "POST_BRIDGE_API_KEY",
}

MAX_TEXT_LENGTH = 2000

# What users of the hosted version can change. Everything else could reach other computers
# in the network of the server, fill its disk, or needs Firefox. Addresses of services are
# left out on purpose.
HOSTED_KEYS = (
    "llm_provider", "openai_api_key", "openai_model", "openrouter_api_key", "openrouter_model",
    "groq_api_key", "groq_model", "script_sentence_length",
    "image_provider", "nanobanana2_api_key", "nanobanana2_model", "nanobanana2_aspect_ratio",
    "openai_image_api_key", "openai_image_model", "openai_image_size", "pexels_api_key",
    "tts_provider", "tts_voice", "edge_tts_voice", "openai_tts_api_key", "openai_tts_model",
    "openai_tts_voice", "caption_style", "font", "stt_provider", "assembly_ai_api_key",
)
# What is left if the operator pays for the texts and images, see config.get_included_services()
INCLUDED_KEYS = ("script_sentence_length", "tts_provider", "tts_voice", "edge_tts_voice", "caption_style", "font")
# OpenAI only allows ChatGPT plans in apps that run on the computer of the user
HOSTED_LLM_PROVIDERS = ("openai", "openrouter", "groq")
# About 40 seconds
HOSTED_MAX_SENTENCES = 8


@dataclass
class Setting:
    """One control on the settings page."""

    key: str
    label: str
    # text, url, model, number, bool, select, multi, numbers, secret, profile
    kind: str = "text"
    help: str = ""
    # For select and multi: (value, label)
    options: list[tuple[str, str]] = field(default_factory=list)
    # Only shown while another setting has one of these values
    when: tuple[str, tuple] | None = None
    minimum: int = 0
    maximum: int = 100000


@dataclass
class Group:
    """Settings that belong together."""

    id: str
    title: str
    help: str
    settings: list[Setting]


def _list_fonts() -> list[tuple[str, str]]:
    """
    Gets the fonts in the fonts folder.

    Returns:
        fonts (list[tuple[str, str]]): File names and labels
    """
    try:
        names = sorted(os.listdir(config.get_fonts_dir()))
    except OSError:
        names = []

    return [
        (name, os.path.splitext(name)[0].replace("_", " ").replace("-", " "))
        for name in names
        if name.lower().endswith((".ttf", ".otf"))
    ]


def _get_groups() -> list[Group]:
    """
    Gets the layout of the settings page.

    Returns:
        groups (list[Group]): The groups in the order they are shown
    """
    openai_note = "Leave it empty to use the OpenAI key from Writing."

    return [
        Group("writing", "Writing", "The language model that writes topics, scripts, titles and posts.", [
            Setting("llm_provider", "Service", "select", options=[
                ("ollama", "Ollama (free, on this computer)"),
                ("chatgpt", "ChatGPT (included in your plan)"),
                ("openai", "OpenAI"),
                ("openrouter", "OpenRouter"),
                ("groq", "Groq"),
                ("custom", "Another OpenAI-compatible service"),
            ]),
            Setting("ollama_base_url", "Ollama address", "url", when=("llm_provider", ("ollama",))),
            Setting("ollama_model", "Model", "model", "For example llama3.2:3b. Get models with \"ollama pull\".",
                    when=("llm_provider", ("ollama",))),
            Setting("chatgpt_model", "Model", "model", "Empty uses the one that ChatGPT recommends.",
                    when=("llm_provider", ("chatgpt",))),
            Setting("openai_api_key", "OpenAI API key", "secret", when=("llm_provider", ("openai",))),
            Setting("openai_model", "Model", "model", when=("llm_provider", ("openai",))),
            Setting("openrouter_api_key", "OpenRouter API key", "secret", when=("llm_provider", ("openrouter",))),
            Setting("openrouter_model", "Model", "model", when=("llm_provider", ("openrouter",))),
            Setting("groq_api_key", "Groq API key", "secret", when=("llm_provider", ("groq",))),
            Setting("groq_model", "Model", "model", when=("llm_provider", ("groq",))),
            Setting("custom_llm_base_url", "Address", "url", "The address that ends before /chat/completions.",
                    when=("llm_provider", ("custom",))),
            Setting("custom_llm_api_key", "API key", "secret", "Not needed for most local servers.",
                    when=("llm_provider", ("custom",))),
            Setting("custom_llm_model", "Model", "model", when=("llm_provider", ("custom",))),
            Setting("script_sentence_length", "Sentences per script", "number",
                    "Four sentences are about 20 seconds.", minimum=1, maximum=60),
            Setting("twitter_language", "Language of posts for X"),
        ]),
        Group("images", "Images", "What is shown while the script is read out.", [
            Setting("image_provider", "Service", "select", options=[
                ("gemini", "Nano Banana 2 (Google Gemini)"),
                ("openai", "OpenAI-compatible"),
                ("pexels", "Pexels (free stock photos)"),
            ]),
            Setting("nanobanana2_api_key", "Gemini API key", "secret", when=("image_provider", ("gemini",))),
            Setting("nanobanana2_model", "Model", when=("image_provider", ("gemini",))),
            Setting("nanobanana2_aspect_ratio", "Aspect ratio", "select",
                    options=[("9:16", "9:16 (fills the screen)"), ("3:4", "3:4"), ("1:1", "1:1")],
                    when=("image_provider", ("gemini",))),
            Setting("nanobanana2_api_base_url", "Address", "url", when=("image_provider", ("gemini",))),
            Setting("openai_image_api_key", "API key", "secret", openai_note, when=("image_provider", ("openai",))),
            Setting("openai_image_model", "Model", when=("image_provider", ("openai",))),
            Setting("openai_image_size", "Size", help="Width x height in pixels.", when=("image_provider", ("openai",))),
            Setting("openai_image_base_url", "Address", "url", when=("image_provider", ("openai",))),
            Setting("pexels_api_key", "Pexels API key", "secret", when=("image_provider", ("pexels",))),
        ]),
        Group("voice", "Voice", "Reads the script out loud.", [
            Setting("tts_provider", "Service", "select", options=[
                ("auto", "Automatic (KittenTTS for English, Edge for the rest)"),
                ("kitten", "KittenTTS (on this computer, English only)"),
                ("edge", "Microsoft Edge (free, many languages)"),
                ("openai", "OpenAI-compatible"),
            ]),
            Setting("tts_voice", "KittenTTS voice", "select", options=[
                (name, name) for name in ("Bella", "Jasper", "Luna", "Bruno", "Rosie", "Hugo", "Kiki", "Leo")
            ], when=("tts_provider", ("kitten", "auto"))),
            Setting("edge_tts_voice", "Edge voice", help="For example de-CH-LeniNeural. Empty picks one that fits the language.",
                    when=("tts_provider", ("edge", "auto"))),
            Setting("openai_tts_api_key", "API key", "secret", openai_note, when=("tts_provider", ("openai",))),
            Setting("openai_tts_model", "Model", when=("tts_provider", ("openai",))),
            Setting("openai_tts_voice", "Voice", when=("tts_provider", ("openai",))),
            Setting("openai_tts_base_url", "Address", "url", "The address that ends before /audio/speech.",
                    when=("tts_provider", ("openai",))),
        ]),
        Group("video", "Captions and video", "How the finished Short looks and sounds.", [
            Setting("caption_style", "Caption style", "select", options=[
                ("bold", "Bold, a few large words at a time"),
                ("clean", "Clean, smaller and in normal case"),
                ("karaoke", "Karaoke, a coloured box follows the voice"),
                ("none", "No captions"),
            ]),
            Setting("font", "Caption font", "select", "Put more .ttf files into the fonts folder to see them here.",
                    options=_list_fonts()),
            Setting("stt_provider", "Caption timing", "select",
                    "Listens to the voice to find out when each word is said.", options=[
                        ("local_whisper", "Whisper (on this computer)"),
                        ("third_party_assemblyai", "AssemblyAI"),
                    ]),
            Setting("whisper_model", "Whisper model", "select", "Larger ones are more precise and slower.",
                    options=[(name, name) for name in
                             ("tiny", "base", "small", "medium", "large-v3", "large-v3-turbo")],
                    when=("stt_provider", ("local_whisper",))),
            Setting("whisper_device", "Run Whisper on", "select",
                    options=[("auto", "Automatic"), ("cpu", "Processor"), ("cuda", "NVIDIA graphics card")],
                    when=("stt_provider", ("local_whisper",))),
            Setting("whisper_compute_type", "Whisper precision", "select",
                    options=[(name, name) for name in ("int8", "int8_float16", "float16", "float32")],
                    when=("stt_provider", ("local_whisper",))),
            Setting("assembly_ai_api_key", "AssemblyAI API key", "secret",
                    when=("stt_provider", ("third_party_assemblyai",))),
            Setting("zip_url", "Background music", "url",
                    "Address of a zip file with songs. Downloaded before the next Short, if the Songs folder is empty."),
            Setting("threads", "Processor threads for rendering", "number", minimum=1, maximum=128),
        ]),
        Group("publishing", "Publishing", "How Shorts and posts go online.", [
            Setting("youtube_visibility", "Visibility of new Shorts", "select",
                    "Used by schedules, and selected first when you publish a draft.",
                    options=[("unlisted", "Unlisted"), ("private", "Private"), ("public", "Public")]),
            Setting("is_for_kids", "Shorts are made for kids", "bool", "YouTube asks this for every video."),
            Setting("firefox_profile", "Default Firefox profile", "profile",
                    "Selected first when you add an account. Only publishing needs one."),
            Setting("headless", "Hide the Firefox window while publishing", "bool"),
            Setting("post_bridge.enabled", "Also post Shorts to TikTok and Instagram with Post Bridge", "bool"),
            Setting("post_bridge.api_key", "Post Bridge API key", "secret", when=("post_bridge.enabled", (True,))),
            Setting("post_bridge.platforms", "Post to", "multi",
                    options=[("tiktok", "TikTok"), ("instagram", "Instagram")], when=("post_bridge.enabled", (True,))),
            Setting("post_bridge.account_ids", "Post Bridge account IDs", "numbers",
                    "Separated by commas. Only needed if you connected several accounts of one platform.",
                    when=("post_bridge.enabled", (True,))),
            Setting("post_bridge.auto_crosspost", "Post without asking", "bool",
                    "The dashboard and schedules only cross-post if this is on.",
                    when=("post_bridge.enabled", (True,))),
        ]),
        Group("outreach", "Outreach",
              "Emails to local businesses. You start them in the terminal with \"python src/main.py\".", [
            Setting("google_maps_scraper_niche", "What to search on Google Maps", help="For example \"hotels in zurich\"."),
            Setting("scraper_timeout", "Seconds to search", "number", minimum=1, maximum=86400),
            Setting("outreach_message_subject", "Email subject", help="{{COMPANY_NAME}} is replaced."),
            Setting("outreach_max_emails", "Emails per run", "number", "The next run goes on with the rest.",
                    minimum=1, maximum=10000),
            Setting("outreach_email_pause", "Seconds between two emails", "number", maximum=3600),
            Setting("email.username", "Email address"),
            Setting("email.password", "Email password", "secret", "Gmail needs an app password here."),
            Setting("email.smtp_server", "SMTP server"),
            Setting("email.smtp_port", "SMTP port", "number", minimum=1, maximum=65535),
        ]),
        Group("app", "Dashboard", "", [
            Setting(PASSWORD_KEY, "Password", "secret",
                    f"Asked for when the dashboard is opened. Needs at least {MIN_PASSWORD_LENGTH} characters, "
                    "and is required before other devices may connect."),
            Setting("verbose", "Show details in the terminal", "bool"),
        ]),
    ]


def _lookup(source: dict, key: str) -> object:
    """
    Gets a value by its path.

    Args:
        source (dict): The configuration
        key (str): A path like "email.password"

    Returns:
        value (object): The value, None if it is missing
    """
    value: object = source
    for part in key.split("."):
        value = value.get(part) if isinstance(value, dict) else None

    return value


def _get_default(key: str) -> object:
    """
    Gets the default of a setting.

    Args:
        key (str): The path of the setting

    Returns:
        default (object): The default, None if the app does not know this setting
    """
    default = _lookup(config.DEFAULTS, key)
    return default if default is not None else _lookup(EXTRA_DEFAULTS, key)


def _get_known_groups() -> list[Group]:
    """
    Gets the groups with the settings this version of the app uses.

    Returns:
        groups (list[Group]): The groups
    """
    groups = _get_groups()
    for group in groups:
        group.settings = [
            setting for setting in group.settings if _get_default(setting.key) is not None
        ]

    return _limit_groups(groups) if config.is_hosted() else groups


def _limit_groups(groups: list[Group]) -> list[Group]:
    """
    Reduces the settings to those of the hosted version.

    Args:
        groups (list[Group]): All groups

    Returns:
        groups (list[Group]): The groups that still have settings
    """
    is_included = bool(config.get_included_services())
    for group in groups:
        if group.id == "writing":
            group.help = ("What is said in a Short." if is_included
                          else "The language model that writes topics, scripts and titles.")
        group.settings = [setting for setting in group.settings
                          if setting.key in (INCLUDED_KEYS if is_included else HOSTED_KEYS)]
        for setting in group.settings:
            setting.options = [
                (value, label.replace("on this computer", "free"))
                for value, label in setting.options
                if (setting.key != "llm_provider" or value in HOSTED_LLM_PROVIDERS)
                and not (is_included and setting.key == "tts_provider" and value == "openai")
            ]
            if setting.key == "script_sentence_length":
                setting.maximum = HOSTED_MAX_SENTENCES
            if setting.key == "font":
                setting.help = ""

    return [group for group in groups if group.settings]


def describe() -> dict:
    """
    Gets everything the settings page shows.

    Returns:
        settings (dict): "groups" with their fields and current values, and "problem"
            if config.json cannot be used
    """
    problem = ""
    try:
        current = load_config()
    except ConfigError as err:
        current, problem = {}, str(err)

    def describe_setting(setting: Setting) -> dict:
        value = _lookup(current, setting.key)
        described = {
            "key": setting.key,
            "label": setting.label,
            "kind": setting.kind,
            "help": setting.help,
            "when": {"key": setting.when[0], "values": list(setting.when[1])} if setting.when else None,
        }

        if setting.kind == "secret":
            variable = ENVIRONMENT_VARIABLES.get(setting.key, "")
            described["is_set"] = bool(value)
            described["environment"] = variable if not value and os.environ.get(variable) else ""
            return described

        if value is None:
            value = _get_default(setting.key)
        if setting.key == "tts_provider" and config.get_included_services():
            value = config.get_tts_provider()
        if setting.kind == "profile":
            path = account_forms.normalize_path(value)
            described["value"] = account_forms.get_profile_id(path) if path else ""
            return described

        if setting.kind in ("select", "multi"):
            options = [{"value": option, "label": label} for option, label in setting.options]
            if setting.kind == "select" and value not in [option["value"] for option in options]:
                # Set by hand. Leaving it out would silently change it with the next save.
                options.append({"value": value, "label": str(value)})
            described["options"] = options
        if setting.kind == "number":
            described |= {"minimum": setting.minimum, "maximum": setting.maximum}

        described["value"] = value
        return described

    return {
        "problem": problem,
        "groups": [
            {
                "id": group.id,
                "title": group.title,
                "help": group.help,
                "fields": [describe_setting(setting) for setting in group.settings],
            }
            for group in _get_known_groups()
        ],
    }


def _check_value(setting: Setting, value: object) -> object:
    """
    Checks a new value.

    Args:
        setting (Setting): The setting
        value (object): The value from the page

    Returns:
        value (object): The value to store

    Raises:
        ValueError: If it cannot be used
    """
    label = setting.label

    if setting.kind == "bool":
        if not isinstance(value, bool):
            raise ValueError(f"{label}: this can only be on or off.")
        return value

    if setting.kind == "number":
        is_number = isinstance(value, (int, float)) and not isinstance(value, bool)
        if not is_number or not math.isfinite(value) or value != int(value):
            raise ValueError(f"{label}: enter a whole number.")
        if not setting.minimum <= value <= setting.maximum:
            raise ValueError(f"{label}: enter a number from {setting.minimum} to {setting.maximum}.")
        return int(value)

    if setting.kind == "multi":
        allowed = [option for option, _ in setting.options]
        if not isinstance(value, list) or any(item not in allowed for item in value):
            raise ValueError(f"{label}: pick from the list.")
        return [option for option in allowed if option in value]

    if setting.kind == "numbers":
        is_list = isinstance(value, list)
        if not is_list or any(isinstance(item, bool) or not isinstance(item, int) for item in value):
            raise ValueError(f"{label}: enter numbers separated by commas.")
        return value

    if not isinstance(value, str):
        raise ValueError(f"{label}: enter a text.")
    value = value.strip()
    if len(value) > MAX_TEXT_LENGTH or re.search(r"[\x00-\x1f]", value):
        raise ValueError(f"{label}: this is too long or has a line break in it.")

    if setting.kind == "profile":
        return account_forms.find_profile(value) if value else ""
    if setting.kind == "select":
        # The current value stays possible, it may have been set by hand
        current = _lookup(load_config(), setting.key)
        allowed = [option for option, _ in setting.options]
        allowed.append(current if current is not None else _get_default(setting.key))
        if value not in allowed:
            raise ValueError(f"{label}: pick from the list.")
    if setting.kind == "url" and value:
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError(f"{label}: enter a full address that starts with http:// or https://.")
    if setting.key == PASSWORD_KEY and 0 < len(value) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"{label}: use at least {MIN_PASSWORD_LENGTH} characters.")

    return value


def save(values: dict, is_local: bool = True) -> list[str]:
    """
    Saves changed settings.

    Args:
        values (dict): New values by key. An empty secret removes it.
        is_local (bool): Whether only this computer can reach the dashboard

    Returns:
        keys (list[str]): The changed keys

    Raises:
        ValueError: If a value cannot be used. Nothing is saved then.
        ConfigError: If config.json cannot be written
    """
    known = {setting.key: setting for group in _get_known_groups() for setting in group.settings}

    updates = {}
    for key, value in values.items():
        if key not in known:
            raise ValueError(f"The dashboard has no setting called '{key}'.")
        updates[key] = _check_value(known[key], value)

    if not is_local and updates.get(PASSWORD_KEY) == "":
        raise ValueError("The password cannot be removed while other devices can reach the dashboard.")

    if updates:
        save_config(updates)
    return list(updates)


def get_password() -> str:
    """
    Gets the password of the dashboard.

    Returns:
        password (str): The password, empty if none is set or there is no config.json yet

    Raises:
        ConfigError: If config.json exists but cannot be read
    """
    if not os.path.exists(os.path.join(config.get_data_dir(), "config.json")):
        return ""

    return config.get_dashboard_password()


def redact(text: str) -> str:
    """
    Removes all configured secrets from a text. Error messages of other servers may
    repeat the key they did not like.

    Args:
        text (str): The text

    Returns:
        text (str): The text that may be shown
    """
    try:
        current = load_config()
    except ConfigError:
        current = {}

    secrets = [_lookup(current, key) for key in config.SECRET_KEYS]
    secrets += [os.environ.get(name) for name in (*ENVIRONMENT_VARIABLES.values(), *config.INCLUDED_KEY_VARIABLES.values())]
    for secret in sorted({str(value) for value in secrets if value}, key=len, reverse=True):
        # A password like "a" would tear the text apart, and says nothing anyway
        if len(secret) >= 4:
            text = text.replace(secret, "[hidden]")

    return text


def _find_keys(text: str) -> list[re.Match]:
    """
    Finds the settings a message is about.

    Args:
        text (str): The message, with names like "tts_provider" or "tts_provider=edge"

    Returns:
        matches (list[re.Match]): The key as group 1, its value or None as group 2
    """
    keys = [setting.key for group in _get_known_groups() for setting in group.settings]
    # "font" or "threads" are also normal words. Longer keys can contain shorter ones.
    names = sorted((key for key in keys if re.search(r"[_.]", key)), key=len, reverse=True)
    pattern = rf"(?<![\w./\\-])({'|'.join(map(re.escape, names))})(?:=([\w-]+))?(?![\w/\\-])"
    return list(re.finditer(pattern, text))


def explain(text: str, place: str = "in Settings") -> str:
    """
    Makes a message fit for the dashboard: without secrets, and with the names of the
    settings page instead of those from config.json.

    Args:
        text (str): The message
        place (str): Where the user can change a setting

    Returns:
        text (str): For example "Gemini API key (Images) is not configured. Set it in
            Settings."
    """
    text = redact(text)
    if config.is_hosted():
        # Nobody but the operator can set one
        text = re.sub(r",? or set the environment variable [A-Z_]+", "", text)
    if "_" not in text and "config.json" not in text:
        # Progress messages arrive several times per second
        return text

    found = {
        setting.key: (group, setting)
        for group in _get_known_groups() for setting in group.settings
    }

    # From the end, so that the other positions stay right
    for match in reversed(_find_keys(text)):
        key, value = match.groups()
        group, setting = found[key]
        name = f"{setting.label} ({group.title})"
        if value is not None:
            # "Service" alone says nothing, and the explanation of an option is too much
            label = dict(setting.options).get(value, value)
            subject = group.title if setting.label == "Service" else setting.label
            name = f"{subject}: {re.split(r' [(]|, ', label)[0]}"
        text = text[:match.start()] + name + text[match.end():]

    return text.replace(" in config.json", f" {place}")


def _describe_result(level: str, text: str) -> dict:
    """
    Prepares a line of the setup check for the settings page.

    Args:
        level (str): "ok", "warn" or "fail"
        text (str): The message of the check

    Returns:
        result (dict): {"level", "text", "setting"}, with the key of the setting to change
            or an empty text
    """
    keys = [match.group(1) for match in _find_keys(text)] if level != "ok" else []
    return {"level": level, "text": explain(text, "below"), "setting": keys[0] if keys else ""}


def run_preflight() -> list[dict]:
    """
    Runs the same checks as "python scripts/preflight_local.py".

    Returns:
        results (list[dict]): See _describe_result()
    """
    try:
        result = subprocess.run(
            [sys.executable, PREFLIGHT_SCRIPT],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            timeout=PREFLIGHT_TIMEOUT,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            check=False,
        )
    except subprocess.TimeoutExpired:
        return [_describe_result("fail", "The checks took too long. Is a server not answering?")]

    lines: list[tuple[str, str]] = []
    for line in result.stdout.splitlines():
        match = re.match(r"\[(OK|WARN|FAIL)\]\s*(.+)", line)
        if match:
            lines.append((match.group(1).lower(), match.group(2)))
        elif lines and line.startswith("  ") and line.strip():
            # An indented line explains the one above
            lines[-1] = (lines[-1][0], f"{lines[-1][1]} {line.strip()}")

    if not lines:
        lines.append(("fail", "The checks could not run. See the terminal."))
        print(redact(result.stderr))

    return [_describe_result(level, text) for level, text in lines]
