import asyncio
import os
import re
import time
import unicodedata

from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from typing import NamedTuple

import aiohttp
import edge_tts
import numpy as np
import soundfile as sf

from api_client import ApiError, send_request
from config import (
    OPENAI_BASE_URL,
    ROOT_DIR,
    get_edge_tts_voice,
    get_openai_tts_api_key,
    get_openai_tts_base_url,
    get_openai_tts_model,
    get_openai_tts_voice,
    get_tts_provider,
    get_tts_voice,
)
from status import info, warning

KITTEN_MODEL = "KittenML/kitten-tts-mini-0.8"
KITTEN_SAMPLE_RATE = 24000

# Text of this length always fits into the model, so a failure has another cause
MIN_SPLIT_LENGTH = 20

EDGE_MAX_ATTEMPTS = 3
EDGE_RETRY_DELAY = 2.0
# The service counts in units of 100 nanoseconds
EDGE_TICKS_PER_SECOND = 10_000_000

# The speech API of OpenAI accepts 4096 characters
OPENAI_MAX_CHARACTERS = 4000

# Narrators for the languages of the Edge voices. The names are what people write into
# the language of an account; the first locale of a language is its default.
EDGE_VOICES = {
    "en-US": ("AndrewNeural", "english", "american english", "englisch"),
    "en-GB": ("OliverNeural", "british english"),
    "en-AU": ("WilliamMultilingualNeural", "australian english"),
    "en-IN": ("PrabhatNeural", "indian english"),
    "af-ZA": ("WillemNeural", "afrikaans"),
    "am-ET": ("AmehaNeural", "amharic", "አማርኛ"),
    "ar-SA": ("HamedNeural", "arabic", "العربية"),
    "ar-EG": ("ShakirNeural", "egyptian arabic"),
    "az-AZ": ("BabekNeural", "azerbaijani"),
    "bg-BG": ("BorislavNeural", "bulgarian", "български"),
    "bn-BD": ("PradeepNeural", "bengali", "bangla", "বাংলা"),
    "bs-BA": ("GoranNeural", "bosnian", "bosanski"),
    "ca-ES": ("EnricNeural", "catalan", "català"),
    "cs-CZ": ("AntoninNeural", "czech", "čeština"),
    "cy-GB": ("AledNeural", "welsh", "cymraeg"),
    "da-DK": ("JeppeNeural", "danish", "dansk"),
    "de-DE": ("ChristophNeural", "german", "deutsch"),
    "de-CH": ("JanNeural", "swiss german", "schweizerdeutsch"),
    "de-AT": ("JonasNeural", "austrian german"),
    "el-GR": ("NestorasNeural", "greek", "ελληνικά"),
    "es-ES": ("AlvaroNeural", "spanish", "español", "castellano"),
    "es-MX": ("JorgeNeural", "mexican spanish", "latin american spanish", "español latino"),
    "et-EE": ("KertNeural", "estonian", "eesti"),
    "fa-IR": ("FaridNeural", "persian", "farsi", "فارسی"),
    "fi-FI": ("HarriNeural", "finnish", "suomi"),
    "fil-PH": ("AngeloNeural", "filipino", "tagalog"),
    "fr-FR": ("YvesNeural", "french", "français"),
    "fr-CA": ("AntoineNeural", "canadian french"),
    "ga-IE": ("ColmNeural", "irish", "gaeilge"),
    "gl-ES": ("RoiNeural", "galician", "galego"),
    "gu-IN": ("NiranjanNeural", "gujarati", "ગુજરાતી"),
    "he-IL": ("AvriNeural", "hebrew", "עברית"),
    "hi-IN": ("MadhurNeural", "hindi", "हिन्दी", "हिंदी"),
    "hr-HR": ("SreckoNeural", "croatian", "hrvatski"),
    "hu-HU": ("TamasNeural", "hungarian", "magyar"),
    "id-ID": ("ArdiNeural", "indonesian", "bahasa indonesia"),
    "is-IS": ("GunnarNeural", "icelandic", "íslenska"),
    "it-IT": ("DiegoNeural", "italian", "italiano"),
    "ja-JP": ("KeitaNeural", "japanese", "日本語"),
    "jv-ID": ("DimasNeural", "javanese"),
    "ka-GE": ("GiorgiNeural", "georgian", "ქართული"),
    "kk-KZ": ("DauletNeural", "kazakh", "қазақша"),
    "km-KH": ("PisethNeural", "khmer"),
    "kn-IN": ("GaganNeural", "kannada", "ಕನ್ನಡ"),
    "ko-KR": ("InJoonNeural", "korean", "한국어"),
    "lo-LA": ("ChanthavongNeural", "lao"),
    "lt-LT": ("LeonasNeural", "lithuanian", "lietuvių"),
    "lv-LV": ("NilsNeural", "latvian", "latviešu"),
    "mk-MK": ("AleksandarNeural", "macedonian", "македонски"),
    "ml-IN": ("MidhunNeural", "malayalam", "മലയാളം"),
    "mn-MN": ("BataaNeural", "mongolian"),
    "mr-IN": ("ManoharNeural", "marathi", "मराठी"),
    "ms-MY": ("OsmanNeural", "malay", "bahasa melayu"),
    "mt-MT": ("JosephNeural", "maltese"),
    "my-MM": ("ThihaNeural", "burmese"),
    "nb-NO": ("FinnNeural", "norwegian", "norsk", "bokmål"),
    "ne-NP": ("SagarNeural", "nepali", "नेपाली"),
    "nl-NL": ("MaartenNeural", "dutch", "nederlands"),
    "nl-BE": ("ArnaudNeural", "flemish", "vlaams"),
    "pl-PL": ("MarekNeural", "polish", "polski"),
    "ps-AF": ("GulNawazNeural", "pashto"),
    "pt-BR": ("AntonioNeural", "portuguese", "português", "brazilian portuguese"),
    "pt-PT": ("DuarteNeural", "european portuguese"),
    "ro-RO": ("EmilNeural", "romanian", "română"),
    "ru-RU": ("DmitryNeural", "russian", "русский"),
    "si-LK": ("SameeraNeural", "sinhala"),
    "sk-SK": ("LukasNeural", "slovak", "slovenčina"),
    "sl-SI": ("RokNeural", "slovenian", "slovene", "slovenščina"),
    "so-SO": ("MuuseNeural", "somali"),
    "sq-AL": ("IlirNeural", "albanian", "shqip"),
    "sr-RS": ("NicholasNeural", "serbian", "srpski", "српски"),
    "su-ID": ("JajangNeural", "sundanese"),
    "sv-SE": ("MattiasNeural", "swedish", "svenska"),
    "sw-KE": ("RafikiNeural", "swahili", "kiswahili"),
    "ta-IN": ("ValluvarNeural", "tamil", "தமிழ்"),
    "te-IN": ("MohanNeural", "telugu", "తెలుగు"),
    "th-TH": ("NiwatNeural", "thai", "ไทย"),
    "tr-TR": ("AhmetNeural", "turkish", "türkçe"),
    "uk-UA": ("OstapNeural", "ukrainian", "українська"),
    "ur-PK": ("AsadNeural", "urdu", "اردو"),
    "uz-UZ": ("SardorNeural", "uzbek"),
    "vi-VN": ("NamMinhNeural", "vietnamese", "tiếng việt"),
    "zh-CN": ("YunxiNeural", "chinese", "mandarin", "中文", "简体中文", "普通话"),
    "zh-TW": ("YunJheNeural", "traditional chinese", "繁體中文"),
    "zh-HK": ("WanLungNeural", "cantonese", "粵語"),
    "zu-ZA": ("ThembaNeural", "zulu"),
}

# How people write the regions of the languages above that have several voices
REGION_NAMES = {
    "AT": ("austria", "austrian", "österreich"),
    "AU": ("australia", "australian", "australien"),
    "BE": ("belgium", "belgian", "belgië", "belgien"),
    "BR": ("brazil", "brazilian", "brasil", "brasilien"),
    "CA": ("canada", "canadian", "kanada", "québec", "quebec"),
    "CH": ("switzerland", "swiss", "schweiz", "suisse"),
    "EG": ("egypt", "egyptian", "ägypten", "مصر"),
    "GB": ("uk", "u.k.", "united kingdom", "great britain", "britain", "british", "england"),
    "HK": ("hong kong", "hongkong", "香港"),
    "IN": ("india", "indian", "indien"),
    "MX": ("mexico", "mexican", "méxico", "mexiko", "latin america", "latin american", "latino", "latam"),
    "PT": ("portugal", "europe", "european"),
    "TW": ("taiwan", "taiwanese", "traditional", "台灣", "台湾", "繁體", "繁体"),
}

# Parts of a language code that stand for a region, see BCP 47
REGION_CODES = {"hant": "TW", "419": "MX"}


class TTSError(RuntimeError):
    """
    Raised when no speech could be generated.
    """


class SpokenWord(NamedTuple):
    """
    A word with the time at which it is spoken, in seconds.
    """

    start: float
    end: float
    text: str


def KittenModel(name: str):
    """
    Loads a KittenTTS model. The package is only imported here because that takes
    seconds, and other engines do not need it.

    Args:
        name (str): The model on Hugging Face

    Returns:
        model (KittenTTS): The model
    """
    from kittentts import KittenTTS

    return KittenTTS(name)


def _find_region(text: str, locales: list[str]) -> str | None:
    """
    Finds the locale of the region that is named together with a language.

    Args:
        text (str): The language in lower case, for example "french (canada)"
        locales (list[str]): The locales of this language

    Returns:
        locale (str | None): One of the locales, None if no region of them is named
    """
    for locale in locales:
        region = locale.split("-")[1]
        names = "|".join(re.escape(name) for name in REGION_NAMES.get(region, ()))
        # A code like "in" or "at" is also a word, so it only counts in brackets
        pattern = rf"\(\s*{region.lower()}\s*\)"
        if names:
            pattern += rf"|(?<!\w)(?:{names})(?!\w)"
        if re.search(pattern, text):
            return locale

    return None


def find_locale(language: str) -> str | None:
    """
    Finds the locale for a language as people write it.

    Args:
        language (str): For example "German", "deutsch", "de", "de-CH", "zh-Hant" or
            "Portuguese (Brazil)". A region without its own voice is ignored.

    Returns:
        locale (str | None): A key of EDGE_VOICES, or None if the language is unknown
    """
    text = str(language or "").strip().casefold().replace("_", "-")

    if re.fullmatch(r"[a-z]{2,3}(-[a-z0-9]+)*", text):
        code = {"no": "nb", "nn": "nb", "tl": "fil", "iw": "he", "in": "id"}.get(
            text.split("-")[0], text.split("-")[0]
        )
        locales = [locale for locale in EDGE_VOICES if locale.split("-")[0] == code]
        # "zh-hant-hk" names a script and a region, the region is last
        regions = [REGION_CODES.get(part, part.upper()) for part in reversed(text.split("-")[1:])]
        exact = [f"{code}-{region}" for region in regions if f"{code}-{region}" in locales]
        if locales:
            return (exact or locales)[0]

    # The first language in the text, "swiss german" is preferred over "german"
    matches = []
    for locale, (_, *names) in EDGE_VOICES.items():
        for name in names:
            match = re.search(rf"(?<!\w){re.escape(name.casefold())}(?!\w)", text)
            if match:
                matches.append((match.start(), -len(name), locale))
    if not matches:
        return None

    found = min(matches)[2]
    locales = [locale for locale in EDGE_VOICES if locale.split("-")[0] == found.split("-")[0]]
    # "Swiss German" already is a region, "German" is not
    return (_find_region(text, locales) if found == locales[0] else None) or found


def is_english(language: str) -> bool:
    """
    Checks if a language is English, which is all that KittenTTS speaks.

    Args:
        language (str): The language of an account. Empty means English.

    Returns:
        is_english (bool): True for every kind of English
    """
    return not str(language or "").strip() or (find_locale(language) or "").startswith("en-")


def choose_tts_provider(language: str) -> str:
    """
    Gets the engine that speaks a language.

    Args:
        language (str): The language of the text

    Returns:
        provider (str): "kitten", "edge" or "openai"
    """
    provider = get_tts_provider()
    if provider == "auto":
        return "kitten" if is_english(language) else "edge"
    return provider


def _choose_edge_voice(language: str) -> str:
    """
    Chooses the Edge voice for a language: the configured one if it speaks the
    language, otherwise the default one of the language.

    Args:
        language (str): The language of the text

    Returns:
        voice (str): The name of the voice, e.g. de-DE-ChristophNeural

    Raises:
        TTSError: If no voice is known for the language
    """
    configured = get_edge_tts_voice()
    locale = find_locale(language or "English")
    if configured and (
        locale is None
        or "Multilingual" in configured
        or configured.split("-")[0].lower() == locale.split("-")[0]
    ):
        return configured

    if locale is None:
        raise TTSError(
            f"No Edge voice is known for the language '{language}'. Correct the language of "
            "the account, or set edge_tts_voice in config.json. "
            "'edge-tts --list-voices' shows all voices."
        )

    voice = f"{locale}-{EDGE_VOICES[locale][0]}"
    if configured:
        warning(f"edge_tts_voice '{configured}' does not speak {language}, using {voice}.")
    return voice


def check_tts_provider(language: str = "English") -> str | None:
    """
    Checks the settings of the engine that speaks a language, without using it.

    Args:
        language (str): The language of the account

    Returns:
        problem (str | None): What to do before speech can be generated, or None if
            everything is configured
    """
    provider = choose_tts_provider(language)

    if provider == "edge":
        try:
            _choose_edge_voice(language)
        except TTSError as e:
            return str(e)

    if provider == "openai":
        if not get_openai_tts_model():
            return (
                "openai_tts_model is not configured. Set it in config.json to a model of the "
                "server at openai_tts_base_url. The speech models of OpenAI itself, like "
                "gpt-4o-mini-tts, are shut down on January 6, 2027."
            )
        # Local servers do not need a key
        if get_openai_tts_base_url() == OPENAI_BASE_URL and not get_openai_tts_api_key():
            return (
                "openai_tts_api_key is not configured. Set it or openai_api_key in "
                "config.json, or set the environment variable OPENAI_API_KEY."
            )

    return None


def _restore_punctuation(text: str, words: list[SpokenWord]) -> list[SpokenWord]:
    """
    Adds the punctuation next to each word. The Edge service returns words without it.

    Args:
        text (str): The spoken text
        words (list[SpokenWord]): The words in the order of the text

    Returns:
        words (list[SpokenWord]): The same words with their punctuation
    """

    def is_punctuation(character: str) -> bool:
        return unicodedata.category(character)[0] == "P"

    result = []
    position = 0
    for word in words:
        start = text.find(word.text, position)
        if start < 0:
            result.append(word)
            continue

        end = start + len(word.text)
        while end < len(text) and is_punctuation(text[end]):
            end += 1
        while start > position and is_punctuation(text[start - 1]):
            start -= 1
        result.append(word._replace(text=text[start:end]))
        position = end
    return result


def _split_text(text: str, limit: int) -> list[str]:
    """
    Splits a text into parts, if possible between sentences.

    Args:
        text (str): The text
        limit (int): The maximum number of characters in a part

    Returns:
        parts (list[str]): The parts
    """
    parts = []
    while len(text) > limit:
        ends = [match.end() for match in re.finditer(r"[.!?…]\s|[。！？]", text[:limit])]
        cut = (ends and ends[-1]) or text.rfind(" ", 0, limit) + 1 or limit
        parts.append(text[:cut].strip())
        text = text[cut:].strip()
    return [part for part in [*parts, text] if part]


async def _request_edge_speech(text: str, voice: str) -> tuple[bytes, list[SpokenWord]]:
    """
    Requests speech from the Edge service.

    Args:
        text (str): The text
        voice (str): The name of the voice

    Returns:
        speech (tuple[bytes, list[SpokenWord]]): The MP3 file and the words
    """
    audio = bytearray()
    words = []
    communicate = edge_tts.Communicate(text, voice, boundary="WordBoundary")
    async for chunk in communicate.stream():
        if chunk["type"] == "audio":
            audio += chunk["data"]
        else:
            start = chunk["offset"] / EDGE_TICKS_PER_SECOND
            end = start + chunk["duration"] / EDGE_TICKS_PER_SECOND
            words.append(SpokenWord(start, end, chunk["text"]))
    return bytes(audio), words


async def _find_other_edge_voice(voice: str) -> str | None:
    """
    Finds a replacement for a voice that Microsoft removed.

    Args:
        voice (str): The name of the voice that does not work

    Returns:
        voice (str | None): Another voice of the same language, or None
    """
    names = [entry["ShortName"] for entry in await edge_tts.list_voices()]
    language, region = voice.split("-")[:2]
    for prefix in (f"{language}-{region}-", f"{language}-"):
        for name in names:
            if name.startswith(prefix) and name != voice:
                return name
    return None


def _run_async(coroutine):
    """
    Runs a coroutine. It gets its own thread, because the caller may be in an event loop.

    Args:
        coroutine (Coroutine): The coroutine

    Returns:
        result (Any): Its result
    """
    with ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(asyncio.run, coroutine).result()


class TTS:
    """
    Class for Text-to-Speech using KittenTTS, Microsoft Edge or an OpenAI-compatible API.
    """

    def __init__(self, language: str = "English") -> None:
        """
        Constructor for TTS Class. The KittenTTS model is loaded on first use.

        Args:
            language (str): The language of the texts

        Returns:
            None
        """
        self.language = language
        # The words of the last text with their times, if the engine reports them
        self.last_words: list[SpokenWord] | None = None
        self._model = None
        self._voice = ""

    def _load_model(self) -> None:
        """
        Loads the KittenTTS model.

        Returns:
            None
        """
        if self._model is not None:
            return

        info(" => Loading the TTS model (downloaded on first use)...")
        try:
            self._model = KittenModel(KITTEN_MODEL)
        except Exception as e:
            raise TTSError(
                f"Could not load the TTS model {KITTEN_MODEL}. The first run needs an "
                f"internet connection to download it. Details: {e}"
            ) from e

    def _select_voice(self) -> None:
        """
        Selects the configured voice. The model must be loaded.

        Returns:
            None
        """
        configured = str(get_tts_voice()).strip()
        voices = {voice.lower(): voice for voice in self._model.available_voices}
        voice = voices.get(configured.lower())
        if voice is None:
            raise TTSError(
                f"Unknown tts_voice '{configured}' in config.json. "
                f"Available voices: {', '.join(self._model.available_voices)}"
            )

        self._voice = voice

    def _split_sentences(self, text: str) -> list[str]:
        """
        Splits a text into sentences that can be spoken.

        Args:
            text (str): The text

        Returns:
            sentences (list[str]): The sentences that contain at least one letter or digit
        """
        # KittenTTS ends a sentence at every dot, "3.5" would become "three, five".
        # Amounts like "$5.50" are fine that way.
        text = re.sub(r"(?<![$€£\d,])(\d[\d,]*)\.(?=\d)", r"\1 point ", text)

        parts = re.split(r"(?<=[.!?…])\s+|(?<=[。！？।؟])\s*|\n+", text)
        return [
            part.strip()
            for part in parts
            if any(character.isalnum() for character in part)
        ]

    def _generate(self, text: str) -> np.ndarray:
        """
        Generates the audio for a sentence. The model only accepts a limited number of
        phonemes, which depends on the content and not on the length of the text, so
        sentences that are too long are halved until they fit.

        Args:
            text (str): The sentence

        Returns:
            audio (np.ndarray): The audio samples
        """
        try:
            return np.asarray(self._model.generate(text, voice=self._voice)).reshape(-1)
        except Exception as e:
            if len(text) < MIN_SPLIT_LENGTH:
                raise TTSError(f"Speech generation failed for '{text}': {e}") from e

        # Not every language uses spaces
        middle = len(text) // 2
        spaces = [match.start() for match in re.finditer(r"\s", text)]
        cut = min(spaces, key=lambda index: abs(index - middle), default=middle)
        if not text[:cut].strip() or not text[cut:].strip():
            cut = middle

        halves = [half for half in (text[:cut], text[cut:]) if self._split_sentences(half)]
        return np.concatenate([self._generate(half.strip()) for half in halves])

    def _speak_with_kitten(self, text: str) -> tuple[np.ndarray, int]:
        """
        Generates speech with KittenTTS, on this computer.

        Args:
            text (str): The text

        Returns:
            speech (tuple[np.ndarray, int]): The audio samples and the sample rate
        """
        letters = [character for character in text if character.isalpha()]
        latin = [c for c in letters if unicodedata.name(c, "").startswith("LATIN")]
        if not is_english(self.language):
            warning(
                f"KittenTTS only speaks English, a text in {self.language} will not be "
                "pronounced correctly. Set tts_provider to 'auto' or 'edge' in config.json."
            )
        elif len(latin) < len(letters) / 2:
            warning(
                "KittenTTS only speaks English. Text in another script will not be "
                "pronounced correctly."
            )

        self._load_model()
        # Read for every text, config.json can change while the app is running
        self._select_voice()
        sentences = self._split_sentences(text)
        audio = np.concatenate([self._generate(sentence) for sentence in sentences])
        return audio, KITTEN_SAMPLE_RATE

    def _speak_with_edge(self, text: str) -> tuple[np.ndarray, int]:
        """
        Generates speech with the online voices of Microsoft Edge and stores the times of
        the words.

        Args:
            text (str): The text

        Returns:
            speech (tuple[np.ndarray, int]): The audio samples and the sample rate
        """
        voice = _choose_edge_voice(self.language)
        was_replaced = False

        attempt = 1
        while True:
            try:
                data, words = _run_async(_request_edge_speech(text, voice))
                break
            except ValueError as e:
                raise TTSError(f"The Edge voice '{voice}' cannot be used: {e}") from e
            except (edge_tts.exceptions.EdgeTTSException, aiohttp.ClientError, OSError) as e:
                # The message of a response error is a long URL
                is_response = isinstance(e, aiohttp.ClientResponseError)
                reason = f"HTTP {e.status}" if is_response else f"{type(e).__name__}: {e}"
                error = TTSError(
                    f"Microsoft Edge returned no speech for the voice '{voice}' ({reason}). "
                    "Check the internet connection and edge_tts_voice in config.json, or use "
                    "another tts_provider."
                )

                # Microsoft removes voices from time to time
                if (
                    isinstance(e, edge_tts.exceptions.NoAudioReceived)
                    and voice != get_edge_tts_voice()
                    and not was_replaced
                ):
                    was_replaced = True
                    other = self._replace_edge_voice(voice)
                    if other:
                        voice = other
                        continue

                if attempt == EDGE_MAX_ATTEMPTS:
                    raise error from e

            delay = EDGE_RETRY_DELAY * 2 ** (attempt - 1)
            warning(f"{reason}. Retrying in {delay:.0f} seconds ({attempt}/{EDGE_MAX_ATTEMPTS})...")
            time.sleep(delay)
            attempt += 1

        audio, sample_rate = self._decode(data, "Microsoft Edge")
        self.last_words = _restore_punctuation(text, words) or None
        return audio, sample_rate

    def _replace_edge_voice(self, voice: str) -> str | None:
        """
        Finds another voice after a default one did not work.

        Args:
            voice (str): The name of the voice

        Returns:
            other (str | None): The name of another voice, or None if there is none
        """
        try:
            other = _run_async(_find_other_edge_voice(voice))
        except (edge_tts.exceptions.EdgeTTSException, aiohttp.ClientError, OSError):
            return None
        if other:
            warning(f"The Edge voice {voice} did not work, trying {other}...")
        return other

    def _speak_with_openai(self, text: str) -> tuple[np.ndarray, int]:
        """
        Generates speech with an OpenAI-compatible API.

        Args:
            text (str): The text

        Returns:
            speech (tuple[np.ndarray, int]): The audio samples and the sample rate
        """
        label = "OpenAI-compatible speech API"
        parts = []
        sample_rate = 0

        for part in _split_text(text, OPENAI_MAX_CHARACTERS):
            try:
                response = send_request(
                    "POST",
                    f"{get_openai_tts_base_url()}/audio/speech",
                    label,
                    get_openai_tts_api_key(),
                    payload={
                        "model": get_openai_tts_model(),
                        "voice": get_openai_tts_voice(),
                        "input": part,
                        "response_format": "wav",
                    },
                    timeout=300,
                )
            except ApiError as e:
                raise TTSError(str(e)) from e
            audio, sample_rate = self._decode(response.content, label)
            parts.append(audio)

        return np.concatenate(parts), sample_rate

    def _decode(self, data: bytes, label: str) -> tuple[np.ndarray, int]:
        """
        Decodes an audio file from a service.

        Args:
            data (bytes): The audio file, in any format that soundfile knows
            label (str): The name of the service for messages

        Returns:
            speech (tuple[np.ndarray, int]): The mono audio samples and the sample rate
        """
        try:
            audio, sample_rate = sf.read(BytesIO(data), dtype="float32", always_2d=True)
        except (sf.SoundFileError, RuntimeError) as e:
            raise TTSError(f"{label} returned something else than audio: {e}") from e
        return audio.mean(axis=1), sample_rate

    def synthesize(
        self, text: str, output_file: str = os.path.join(ROOT_DIR, ".mp", "audio.wav")
    ) -> str:
        """
        Converts text to speech. Afterwards, last_words contains the times of the words
        if the engine reports them, otherwise None.

        Args:
            text (str): The text to speak
            output_file (str): Path of the WAV file to write

        Returns:
            output_file (str): Path of the written WAV file

        Raises:
            TTSError: If the text contains nothing to speak or the generation fails
        """
        self.last_words = None
        text = str(text or "")
        if not any(character.isalnum() for character in text):
            raise TTSError("There is no text to convert to speech.")

        problem = check_tts_provider(self.language)
        if problem:
            raise TTSError(problem)

        speak = {
            "kitten": self._speak_with_kitten,
            "edge": self._speak_with_edge,
            "openai": self._speak_with_openai,
        }[choose_tts_provider(self.language)]
        audio, sample_rate = speak(text)
        if audio.size == 0:
            raise TTSError("The TTS engine returned no audio.")

        try:
            os.makedirs(os.path.dirname(os.path.abspath(output_file)), exist_ok=True)
            sf.write(output_file, audio, sample_rate, format="WAV")
        except (OSError, sf.SoundFileError) as e:
            raise TTSError(f"Could not write the audio to {output_file}: {e}") from e

        return output_file
