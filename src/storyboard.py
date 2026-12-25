"""
Everything that is written for a video: topic, script, image prompts, title, description and
tags, and the timing of the script in the finished voiceover.
"""

import re
import json
import math
import unicodedata

from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Callable

from config import get_image_provider, get_verbose
from llm_provider import EmptyReplyError, LLMError, generate_json, generate_text
from status import warning

# LLM replies that cannot be used are requested again, but not forever
MAX_LLM_ATTEMPTS = 3
# Requests for a whole storyboard, before the simple prompts are used
MAX_STORYBOARD_ATTEMPTS = 3

# Limits of YouTube
MAX_TITLE_LENGTH = 100
MAX_DESCRIPTION_LENGTH = 5000
MAX_TAGS_LENGTH = 500
MAX_TAGS = 12
MAX_HASHTAGS = 3

MAX_SCRIPT_LENGTH = 5000
# One image each, about 3.5 seconds of speech per image
MAX_SCENES = 10
SCRIPT_CHARACTERS_PER_IMAGE = 50
MAX_SENTENCE_WORDS = 26
MAX_SENTENCE_LENGTH = 200

TOPIC_IDEAS = 6
# For somebody who starts, see StoryWriter.write_start()
MAX_START_TOPIC_LENGTH = 90
MAX_NAME_LENGTH = 40
MAX_RECENT_TITLES = 30

# Chinese and Japanese, which are written without spaces
CJK_PATTERN = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]")
SENTENCE_END = re.compile(r"(?<=[.!?…])[\"'”’»]*\s+|(?<=[。！？।؟])\s*")

MIN_WORD_DURATION = 0.06
# Scenes change slightly before the first word, which feels in time with the voice
SCENE_LEAD = 0.1

DEFAULT_STYLE = (
    "Cinematic photograph, natural light, shallow depth of field, rich but realistic colors"
)
IMAGE_RULES = "Vertical composition, main subject in the center, no text, no letters, no watermark"

GENERATED_IMAGE_RULES = """"image_prompt", in English, for an image generator that knows nothing but this one prompt:
- It shows what the narration of the same scene says, as one moment a camera could capture: who or what, doing what, where, and from which angle.
- Start with the main subject, name it in every prompt and describe its looks with the same words every time. Never write "he", "it" or "the same".
- Vary the shots: wide view, close-up, from above, from below.
- No text, numbers, charts, maps, logos or split screens."""
# A search finds nothing that fits a long description
STOCK_PHOTO_RULES = """"image_prompt", in English: what to type into the search of a stock photo website to find a photo for the narration of the same scene.
- 2 to 4 words: the main subject first, then what it does, what it is made of or where it is. For example "honey jar", "honeycomb macro bees", "beekeeper lifting frame".
- Only things that photographers often take pictures of. For something that cannot be photographed, such as a chemical process or a study, search for the closest real thing that viewers connect with it.
- Every search must make sense without the others. "jar" alone finds candles and pasta, so write "honey jar".
- A different search for every image, so that the photos do not look alike.
- No names of people, no numbers, no adjectives for mood, light or style."""

# Phrases that make every generated video sound the same. A hit costs another request.
CLICHES = re.compile(
    r"\b(?:did you know|have you ever wondered|in this (?:video|short)|welcome (?:back|to)|"
    r"let's dive|dive into|buckle up|stay tuned|(?:like|follow) and subscribe|subscribe (?:for|to)|"
    r"wusstest du|wussten sie|hast du dich (?:je|schon)|in diesem video|willkommen (?:zu|bei)|"
    r"sab[ií]as que|alguna vez te has preguntado|en este v[ií]deo|bienvenid[oa]s|"
    r"(?:savais-tu|saviez-vous|le saviez)|dans cette vid[ée]o|bienvenue (?:sur|dans)|"
    r"lo sapevi|sapevi che|in questo video|voc[êe] sabia|neste v[ií]deo)\b|"
    r"知っていましたか|ご存知ですか|この動画では|你知道吗|在这个视频",
    re.IGNORECASE,
)
# Common words that no other language with Latin letters uses all the time
ENGLISH_WORDS = {"the", "and", "with", "that", "its", "this", "are", "from", "they", "which", "when"}
# Languages that are not written with Latin letters, by the beginning of the Unicode names
# of their letters. Small models sometimes switch to Chinese or English.
SCRIPTS = {
    ("CJK", "HIRAGANA", "KATAKANA"): "japanese ja",
    ("CJK",): "chinese mandarin cantonese zh",
    ("HANGUL",): "korean ko",
    ("CYRILLIC",): "russian ru ukrainian uk bulgarian bg belarusian be macedonian mk kazakh kk "
    "mongolian mn kyrgyz ky tajik tg",
    ("ARABIC",): "arabic ar persian farsi fa urdu ur pashto ps",
    ("HEBREW",): "hebrew he yiddish yi",
    ("GREEK",): "greek el",
    ("DEVANAGARI",): "hindi hi marathi mr nepali ne",
    ("BENGALI",): "bengali bangla bn assamese as",
    ("TAMIL",): "tamil ta",
    ("TELUGU",): "telugu te",
    ("KANNADA",): "kannada kn",
    ("MALAYALAM",): "malayalam ml",
    ("GUJARATI",): "gujarati gu",
    ("GURMUKHI", "ARABIC"): "punjabi pa",
    ("SINHALA",): "sinhala si",
    ("THAI",): "thai th",
    ("LAO",): "lao lo",
    ("KHMER",): "khmer km",
    ("MYANMAR",): "burmese my",
    ("GEORGIAN",): "georgian ka",
    ("ARMENIAN",): "armenian hy",
    ("ETHIOPIC",): "amharic am tigrinya ti",
}

TOPIC_SCHEMA = {
    "type": "object",
    "properties": {
        "ideas": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "properties": {
                    # Written first: a model that has to name its evidence invents less
                    "evidence": {"type": "string"},
                    "topic": {"type": "string"},
                },
                "required": ["evidence", "topic"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["ideas"],
    "additionalProperties": False,
}
CHANNEL_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "ideas": TOPIC_SCHEMA["properties"]["ideas"],
    },
    "required": ["name", "ideas"],
    "additionalProperties": False,
}
STORYBOARD_SCHEMA = {
    "type": "object",
    "properties": {
        # Written first, so that models plan the video before they write it
        "facts": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "payoff": {"type": "string"},
        "visual_style": {"type": "string"},
        "scenes": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "properties": {
                    "narration": {"type": "string"},
                    "image_prompt": {"type": "string"},
                    # Long sentences get a second image
                    "second_image_prompt": {"type": "string"},
                },
                "required": ["narration", "image_prompt", "second_image_prompt"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["facts", "payoff", "visual_style", "scenes"],
    "additionalProperties": False,
}
METADATA_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "description": {"type": "string"},
        "tags": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["title", "description", "tags"],
    "additionalProperties": False,
}


class VideoGenerationError(RuntimeError):
    """
    Raised when no video could be generated. The message tells the user why.
    """


@dataclass
class StoryScene:
    """
    A part of the script and the image that is shown while it is spoken. The image and the
    times (in seconds) are filled in while the video is created.
    """

    narration: str
    image_prompt: str
    image_path: str | None = None
    start: float = 0.0
    end: float = 0.0


# Text helpers


def text_length(text: str) -> int:
    """
    Gets the length of a text the way websites count it, where an emoji counts as two.

    Args:
        text (str): The text

    Returns:
        length (int): The length in UTF-16 code units
    """
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def truncate(text: str, limit: int) -> str:
    """
    Shortens a text at a word boundary.

    Args:
        text (str): The text
        limit (int): The maximum length

    Returns:
        text (str): The text, at most as long as the limit
    """
    if text_length(text) <= limit:
        return text

    end = min(limit, len(text))
    while text_length(text[:end]) > limit:
        end -= 1

    if not text[end].isspace():
        # Text without spaces (e.g. Japanese) can only be cut between characters
        boundary = max((i for i in range(end) if text[i].isspace()), default=0)
        if boundary >= end // 2:
            end = boundary

    return text[:end].rstrip(" \t\r\n,;:-–—|&#")


def close_hashtags(text: str) -> str:
    """
    Adds a space after every hashtag or mention at the end of a line. YouTube Studio opens
    a list of suggestions until then. The list covers other elements, and a line break
    could pick a suggestion.

    Args:
        text (str): The text

    Returns:
        text (str): The text as it has to be typed
    """
    return re.sub(r"([#@]\S+)(?=\n|$)", r"\1 ", text)


def truncate_typed(text: str, limit: int) -> str:
    """
    Shortens a text so that it is not too long either with the spaces that are typed
    after hashtags.

    Args:
        text (str): The text
        limit (int): The maximum length of the typed text

    Returns:
        text (str): The shortened text, without these spaces
    """
    shortened = truncate(text, limit)
    allowed = limit
    while (excess := text_length(close_hashtags(shortened)) - limit) > 0:
        allowed -= excess
        shortened = truncate(text, allowed)

    return shortened


def strip_quotes(text: str) -> str:
    """
    Removes the quotes LLMs like to put around their whole answer.

    Args:
        text (str): The text

    Returns:
        text (str): The text without surrounding quotes
    """
    text = text.strip()
    for opening, closing in ('""', "''", "“”", "„“", "«»", "「」", "``"):
        inner = text[1:-1]
        if (
            len(text) > 2
            and text[0] == opening
            and text[-1] == closing
            and opening not in inner
            and closing not in inner
        ):
            return inner.strip()

    return text


def clean_script(text: str) -> str:
    """
    Removes everything from a script that cannot be spoken, such as Markdown and emojis.
    Punctuation, apostrophes and accents stay, they are needed for the pronunciation.

    Args:
        text (str): The generated script

    Returns:
        script (str): The cleaned script
    """
    cleaned = []
    for character in text.replace("´", "'"):
        category = unicodedata.category(character)

        if character in "*#`~|<>[]{}\\^" or "\ufe00" <= character <= "\ufe0f":
            # Markdown, or what makes an emoji out of a preceding symbol
            continue
        if character == "_" or character.isspace():
            cleaned.append(" ")
        elif character in "°\u200c\u200d":
            # Degrees are spoken, the invisible joiners belong to the spelling of some languages
            cleaned.append(character)
        elif category in ("So", "Sk", "Me", "Cc", "Cf", "Cs", "Co", "Cn"):
            # Emojis, their skin tones and invisible characters
            continue
        else:
            cleaned.append(character)

    script = " ".join("".join(cleaned).split())
    # What is left of combined emojis
    script = re.sub(r"(?<!\w)\u200d|\u200d(?!\w)", "", script)
    return strip_quotes(script)


def clean_narration(text: str) -> str:
    """
    Cleans the narration of one scene. Labels and stage directions are not spoken.

    Args:
        text (str): The generated narration

    Returns:
        narration (str): The narration with punctuation at the end, may be empty
    """
    text = re.sub(r"\[[^\]]*\]|\(\s*(?:music|sound|pause|sfx)[^)]*\)", " ", text, flags=re.I)
    text = re.sub(
        r"^\W*(?:(?:scene|szene|escena|scène)\s*\d+|narrator|narration|voice-?over|hook)\s*[:\-–]\s*",
        "",
        text,
        flags=re.IGNORECASE,
    )
    narration = clean_script(text)
    if not any(character.isalnum() for character in narration):
        return ""

    if narration[-1].isalnum():
        # Without it, the voice runs into the next scene
        narration += "。" if CJK_PATTERN.match(narration[-1]) else "."

    return narration


def clean_title(text: str) -> str:
    """
    Extracts the title from an LLM reply.

    Args:
        text (str): The LLM reply

    Returns:
        title (str): The title on a single line, may be empty
    """
    # YouTube does not accept angle brackets
    text = re.sub(r"[<>*`]", "", text)
    lines = [" ".join(line.split()) for line in text.splitlines()]
    lines = [line for line in lines if line]

    # "Here is your title:"
    while len(lines) > 1 and lines[0].endswith(":"):
        lines.pop(0)

    title = lines[0] if lines else ""
    title = re.sub(r"^#+\s+", "", title)
    title = re.sub(r"^title\s*:\s*", "", title, flags=re.IGNORECASE)

    return strip_quotes(title)


def clean_tags(tags: list) -> list[str]:
    """
    Makes tags usable for YouTube, which separates them with commas and limits their
    total length.

    Args:
        tags (list): The generated tags

    Returns:
        tags (list[str]): The usable tags without duplicates
    """
    cleaned = []
    length = 0
    for tag in tags:
        tag = " ".join(re.sub(r"[<>#,\"]", " ", str(tag)).split())
        if not tag or tag.casefold() in (other.casefold() for other in cleaned):
            continue

        # Tags with spaces count with two quotes
        length += text_length(tag) + 1 + (2 if " " in tag else 0)
        if len(cleaned) == MAX_TAGS or length > MAX_TAGS_LENGTH:
            break
        cleaned.append(tag)

    return cleaned


def add_hashtags(description: str, tags: list[str]) -> str:
    """
    Adds the first tags as hashtags to a description that has none.

    Args:
        description (str): The description
        tags (list[str]): The cleaned tags

    Returns:
        description (str): The description, not longer than YouTube allows
    """
    hashtags = []
    if not re.search(r"(?:^|\s)#\w", description):
        for tag in tags:
            words = re.findall(r"\w+", tag)
            hashtag = "#" + "".join(word[0].upper() + word[1:] for word in words)
            is_new = hashtag.casefold() not in (other.casefold() for other in hashtags)
            # Longer ones are sentences, nobody searches for them
            if words and len(words) <= 3 and is_new:
                hashtags.append(hashtag)

    ending = "\n\n" + " ".join(hashtags[:MAX_HASHTAGS]) if hashtags else ""
    # One more for the space that is typed after the last hashtag
    limit = MAX_DESCRIPTION_LENGTH - (text_length(ending) + 1 if ending else 0)
    return truncate_typed(description.strip(), limit) + ending


def split_sentences(text: str) -> list[str]:
    """
    Splits a text after every sentence.

    Args:
        text (str): The text

    Returns:
        sentences (list[str]): The sentences
    """
    return [part.strip() for part in SENTENCE_END.split(text) if part.strip()]


def join_narrations(narrations: list[str]) -> str:
    """
    Joins sentences to a script.

    Args:
        narrations (list[str]): The sentences

    Returns:
        script (str): The script
    """
    script = ""
    for narration in narrations:
        is_unspaced = not script or script[-1] in "。！？、，；" or CJK_PATTERN.match(script[-1])
        separator = "" if is_unspaced else " "
        script += separator + narration

    return script


def _speech_length(text: str) -> float:
    """
    Gets how long it takes to say something.

    Args:
        text (str): The text

    Returns:
        length (float): The number of Latin letters that take the same time
    """
    # A character of Chinese or Japanese is about a syllable
    return len(text) + 1.5 * len(CJK_PATTERN.findall(text))


def count_images(script: str) -> int:
    """
    Gets how many images a video needs, so that it does not get boring.

    Args:
        script (str): The script

    Returns:
        count (int): The number of images, at most MAX_SCENES
    """
    count = math.ceil(_speech_length(script) / SCRIPT_CHARACTERS_PER_IMAGE)
    return max(1, min(count, MAX_SCENES))


def halve(sentence: str) -> tuple[str, str] | None:
    """
    Splits a sentence in the middle, preferably where the voice pauses.

    Args:
        sentence (str): The sentence

    Returns:
        halves (tuple[str, str] | None): Both parts, None if the sentence is too short
    """
    middle = len(sentence) / 2
    pauses = [match.end() for match in re.finditer(r"[,;:،.!?…]\s+|[、，；。！？]\s*", sentence)]
    spaces = [match.end() for match in re.finditer(r"\s+", sentence)]
    if not spaces and CJK_PATTERN.search(sentence):
        spaces = [int(middle)]

    for cuts, furthest in ((pauses, len(sentence) / 5), (spaces, len(sentence) / 4)):
        cut = min(cuts, key=lambda index: abs(index - middle), default=0)
        if abs(cut - middle) <= furthest:
            first, second = sentence[:cut].strip(), sentence[cut:].strip()
            is_complete = join_narrations([first, second]) == sentence
            if split_words(first) and split_words(second) and is_complete:
                return first, second

    return None


def split_scenes(script: str) -> list[str]:
    """
    Splits a script into parts that are each shown with one image: a sentence, half of a
    long sentence, or several sentences if there would be too many images otherwise.

    Args:
        script (str): The script

    Returns:
        parts (list[str]): The parts, at most MAX_SCENES
    """
    parts = split_sentences(script)

    while len(parts) < count_images(script):
        index = max(range(len(parts)), key=lambda i: _speech_length(parts[i]))
        halves = halve(parts[index])
        if halves is None or _speech_length(parts[index]) <= SCRIPT_CHARACTERS_PER_IMAGE:
            break
        parts[index : index + 1] = halves

    while len(parts) > MAX_SCENES:
        # The two neighbours that are shortest together
        index = min(range(len(parts) - 1), key=lambda i: len(parts[i]) + len(parts[i + 1]))
        parts[index : index + 2] = [join_narrations(parts[index : index + 2])]

    return parts


def parse_image_prompts(completion: str) -> list[str]:
    """
    Extracts the image prompts from an LLM reply. The JSON array may be wrapped in an
    object, in Markdown or in text, and it may be slightly broken.

    Args:
        completion (str): The LLM reply

    Returns:
        image_prompts (list[str]): The image prompts, empty if there are none
    """

    def collect(value: object) -> list[str]:
        if isinstance(value, str):
            return [value.strip()] if value.strip() else []
        if isinstance(value, list):
            return [
                prompt
                for item in value
                for prompt in (collect(item) if isinstance(item, list) else collect(item)[:1])
            ]
        if isinstance(value, dict):
            lists = [item for item in value.values() if isinstance(item, list)]
            if lists:
                return collect(lists[0])
            texts = [item for item in value.values() if isinstance(item, str)]
            if not texts:
                # {"image_prompts": {"1": "...", "2": "..."}}
                return [prompt for item in value.values() for prompt in collect(item)]
            if all(re.search(r"\d", key) for key in value):
                # {"image_prompt_1": "...", "image_prompt_2": "..."}
                return collect(texts)
            # {"id": 1, "prompt": "..."}
            return collect(max(texts, key=len))
        return []

    decoder = json.JSONDecoder(strict=False)
    values = []
    prompts = []
    position = 0
    while match := re.compile(r"[\[{]").search(completion, position):
        try:
            value, position = decoder.raw_decode(completion, match.start())
            found = collect(value)
            if found:
                values.append(value)
                prompts += found
        except ValueError:
            position = match.end()

    if len(prompts) == 1 and len(values) == 1 and isinstance(values[0], dict):
        # {"opening": "...", "ending": "..."}, but not the style in {"prompt": "...", "style": "..."}
        prompts = [
            text
            for item in values[0].values()
            for text in collect(item if isinstance(item, str) else "")
            if len(text) >= len(prompts[0]) / 2
        ] or prompts

    if prompts:
        return prompts

    # Not valid JSON, e.g. because of a trailing comma or a missing bracket
    start = completion.find("[")
    if start != -1:
        quoted = re.findall(r'"((?:[^"\\]|\\.)+)"(?!\s*:)', completion[start:], re.DOTALL)
        prompts = [" ".join(text.replace('\\"', '"').split()) for text in quoted]
        prompts = [prompt for prompt in prompts if prompt]
        if prompts:
            return prompts

    # A plain list, one prompt per line
    items = re.findall(r"^\s*(?:\d+[.)]|[-*•])\s+(.+)$", completion, re.MULTILINE)
    return [strip_quotes(item.replace("**", "").rstrip(",")) for item in items]


def compose_image_prompt(description: str, style: str) -> str:
    """
    Adds what all images of a video have in common to the description of one image. Not for
    stock photos, whose description is a search.

    Args:
        description (str): What the image shows
        style (str): The visual style of the video

    Returns:
        prompt (str): The complete prompt
    """
    if get_image_provider() == "pexels":
        return description.strip()
    parts = [description, style, IMAGE_RULES]
    return " ".join(f"{part.strip().rstrip('.')}." for part in parts if part.strip())


def is_in_language(text: str, language: str) -> bool:
    """
    Checks if a text can be in a language: whether it uses the right letters, and whether
    it is English instead.

    Args:
        text (str): The text
        language (str): The language as the user wrote it

    Returns:
        is_in_language (bool): False if it is certainly another language
    """
    words = re.findall(r"\w+", language.casefold())
    if not words:
        return True

    expected = tuple(
        script for scripts, names in SCRIPTS.items() if words[0] in names.split() for script in scripts
    )
    # Serbian and a few others have two alphabets
    if not expected and words[0] not in ("serbian", "sr", "bosnian", "bs", "uzbek", "uz"):
        # A language can also be written in its own letters, e.g. "日本語"
        name = unicodedata.name(words[0][0], "LATIN").split()[0].split("-")[0]
        expected = ("CJK", "HIRAGANA", "KATAKANA") if name == "CJK" else (name,)

    letters = [character for character in text if character.isalpha()]
    matching = [c for c in letters if unicodedata.name(c, "").startswith(expected or ("",))]
    # Names of people and brands keep their letters
    if len(matching) < len(letters) * 0.4:
        return False

    spoken = re.findall(r"[a-z']+", text.casefold())
    is_english = sum(word in ENGLISH_WORDS for word in spoken) > max(1, 0.12 * len(text.split()))
    return words[0] in ("english", "en") or not is_english


def _keywords(text: str) -> set[str]:
    """
    Gets what a title is about, to compare it with others.

    Args:
        text (str): The title

    Returns:
        keywords (set[str]): Beginnings of the longer words, or pairs of characters
    """
    text = text.casefold()
    pairs = set()
    for run in re.findall(rf"{CJK_PATTERN.pattern}+", text):
        pairs |= {run[i : i + 2] for i in range(len(run) - 1)}

    # Without the ending, so that "octopus" is the same as "octopuses"
    words = re.findall(r"\w{4,}", CJK_PATTERN.sub(" ", text))
    return pairs | {word[:5] for word in words}


def is_similar(topic: str, titles: list[str]) -> bool:
    """
    Checks if a video about nearly the same topic exists already.

    Args:
        topic (str): The new topic
        titles (list[str]): Titles and topics of existing videos

    Returns:
        is_similar (bool): Whether most words of a title are in the topic, or the other way round
    """
    new = _keywords(topic)
    for title in titles:
        old = _keywords(title)
        smaller = min(len(new), len(old))
        if smaller >= 2 and len(new & old) / smaller >= 0.6:
            return True

    return False


# Writing


class StoryWriter:
    """
    Lets the LLM write everything for the videos of one channel. Structured requests give the
    best results. If the model cannot answer them, simple prompts are used.
    """

    def __init__(self, niche: str, language: str, persona: str = "") -> None:
        """
        Constructor for StoryWriter Class.

        Args:
            niche (str): What the channel is about
            language (str): The language of everything the viewers hear and read
            persona (str): The voice and style of the channel, may be empty

        Returns:
            None
        """
        self._niche = niche
        self._language = language
        self._persona = " ".join(persona.split())

    def _system(self, role: str) -> str:
        """
        Gets the system prompt.

        Args:
            role (str): What the model does

        Returns:
            system (str): The system prompt
        """
        system = f"{role} The channel is about: {self._niche}."
        if self._persona:
            system += (
                f" The channel has a fixed voice, which must be recognizable in every sentence: "
                f"{self._persona}"
            )
        return system

    def _with_persona(self, prompt: str) -> str:
        """
        Adds the persona to a simple prompt.

        Args:
            prompt (str): The prompt

        Returns:
            prompt (str): The prompt, unchanged if there is no persona
        """
        if not self._persona:
            return prompt
        return f"{prompt}\nWrite in the voice of this channel: {self._persona}"

    def _ask_until(self, prompt: str, clean: Callable[[str], object], name: str):
        """
        Sends a simple prompt until the reply can be used.

        Args:
            prompt (str): The prompt
            clean (Callable[[str], object]): Turns the reply into the result, falsy if unusable
            name (str): What is generated, for the messages

        Returns:
            result (Any): The first truthy result, None if there was none
        """
        for _ in range(MAX_LLM_ATTEMPTS):
            try:
                result = clean(generate_text(prompt))
            except EmptyReplyError:
                result = None
            if result:
                return result

            if get_verbose():
                warning(f"The generated {name} is not usable. Retrying...")

        return None

    # Topic

    def write_topic(self, recent_titles: list[str]) -> str:
        """
        Finds a topic for a new video.

        Args:
            recent_titles (list[str]): Titles and topics of existing videos, newest last

        Returns:
            topic (str): The topic, a single sentence

        Raises:
            VideoGenerationError: If the LLM returned nothing usable
        """
        recent = [" ".join(title.split()) for title in recent_titles if title.strip()]
        recent = list(dict.fromkeys(recent))[-MAX_RECENT_TITLES:]
        avoid = ""
        if recent:
            avoid = "These videos exist already. Do not repeat or rephrase any of them:\n"
            avoid += "\n".join(f"- {title}" for title in recent)

        prompt = f"""Suggest {TOPIC_IDEAS} topics for the next short video of the channel, as JSON.

"evidence": how people know that it is true, in a few words: the person, document, measurement or event. Only suggest true stories that an encyclopedia has an article about. If you are not sure, take a better known one. A correct familiar topic is better than an invented surprise.
"topic": one plain sentence in {self._language} with at most 20 words. It calls ONE specific thing by its name (a person, an event, a place, an object, a method) and says what is surprising about it, so that the viewer can retell it to a friend. Never tease with "a man" or "one country". No general overviews, no lists, no questions.

The {TOPIC_IDEAS} topics are about clearly different things. The one that most people would stop scrolling for comes first.

{avoid}""".strip()

        topics = []
        try:
            for _ in range(2):
                reply = generate_json(prompt, TOPIC_SCHEMA, system=self._system(
                    "You plan short vertical videos for a YouTube channel."
                ))
                topics = [strip_quotes(clean_script(idea["topic"])) for idea in reply["ideas"]]
                topics = [topic for topic in topics if topic]
                for topic in topics:
                    if not is_similar(topic, recent) and is_in_language(topic, self._language):
                        return topic
        except LLMError as e:
            self._report_fallback("topics", e)

        prompt = f"Please generate a specific video idea that takes about the following topic: {self._niche}. Make it exactly one sentence in the language {self._language}. Only return the topic, nothing else.\n{avoid}"
        fallback = self._ask_until(
            self._with_persona(prompt),
            lambda reply: strip_quotes(" ".join(reply.replace("*", "").split())),
            "topic",
        )
        topic = fallback or (topics[0] if topics else "")
        if not topic:
            raise VideoGenerationError("The LLM returned no usable topic.")

        return topic

    def write_start(self, count: int) -> dict:
        """
        Finds a name for a new channel, and topics for its first video.

        Args:
            count (int): How many topics

        Returns:
            start (dict): "name", and "topics" with at most this many short texts

        Raises:
            VideoGenerationError: If the LLM returned nothing usable
        """
        prompt = f"""Help somebody to start a channel for short vertical videos. Reply as JSON.

"name": a name for the channel that people remember, one to three words, at most 22 characters. It says what the channel is about without "facts", "daily", "hub", "channel" or "TV". No emojis.
"ideas": {count} topics for the very first video, about clearly different things.
"evidence": how people know that it is true, in a few words. Only suggest true stories that an encyclopedia has an article about. If you are not sure, take a better known one.
"topic": a headline in {self._language} with 4 to 9 words about ONE specific thing that it calls by its name. Whoever reads it needs to know the answer. No lists, no "you won't believe", no period at the end.""".strip()

        try:
            reply = generate_json(prompt, CHANNEL_SCHEMA, system=self._system(
                "You plan short vertical videos for a YouTube channel."
            ))
        except LLMError as e:
            raise VideoGenerationError(f"The LLM returned no usable topics: {e}") from e
        topics = [strip_quotes(clean_script(idea["topic"])).rstrip(".") for idea in reply["ideas"]]
        topics = list(dict.fromkeys(truncate(topic, MAX_START_TOPIC_LENGTH) for topic in topics if topic))
        if not topics:
            raise VideoGenerationError("The LLM returned no usable topics.")
        return {"name": truncate(strip_quotes(clean_script(reply["name"])), MAX_NAME_LENGTH), "topics": topics[:count]}

    def _report_fallback(self, name: str, reason: Exception) -> None:
        """
        Tells the user that a structured request failed.

        Args:
            name (str): What was requested
            reason (Exception): The error

        Returns:
            None
        """
        if get_verbose():
            warning(f"The model could not write the {name} as JSON ({reason}). Asking simply...")

    # Script and images

    def _storyboard_prompt(self, topic: str, sentences: int) -> str:
        """
        Creates the prompt for a whole storyboard.

        Args:
            topic (str): The topic of the video
            sentences (int): The length of the script

        Returns:
            prompt (str): The prompt
        """
        n_scenes = min(sentences, MAX_SCENES)
        persona = ""
        if self._persona:
            persona = (
                f"\n- The narrator is a character: {self._persona}. The word choice and the "
                "attitude of every sentence show it, but the facts stay correct."
            )
        image_rules = STOCK_PHOTO_RULES if get_image_provider() == "pexels" else GENERATED_IMAGE_RULES
        per_scene = "ONE short sentence"
        if sentences > n_scenes:
            per_scene = f"about {round(sentences / n_scenes)} short sentences"

        return f"""Write the storyboard of a short vertical video as JSON.

Topic: {topic}
Language of the narration: {self._language}
Number of scenes: exactly {n_scenes}

"facts": what you know for certain about the topic, one short sentence each, with exact numbers, names, places and years. If the topic itself contains a mistake, write down what is true. Leave out everything you would have to guess, and call a theory a theory.

"payoff": the one fact that answers why or how the surprising part is possible. It must be new and concrete, not an opinion or a summary. The viewer gets it last.

"narration", read aloud by one voice, {per_scene} per scene, 5 to 14 words each:
- Scene 1 is the hook: the most surprising concrete claim, with the subject named in full. Somebody who knows nothing about it must understand it and want to know why.
- Each scene in between adds one of the facts. Order them so that each one follows from the one before or raises the next question.
- The last scene is the payoff. End it so that the first sentence could directly follow it, because the video starts again.
- Write the way people talk to a friend: plain words, active verbs, complete and grammatical sentences in natural {self._language}. Say who or what is meant instead of a vague "it" or "this".
- Leave out every sentence that would fit another video as well, such as "nature is amazing" or "it changed everything".
- Never write "did you know", "in this video", "imagine", a greeting, a call to subscribe or a moral.
- Only what is spoken: no labels, no stage directions, no emojis.{persona}

{image_rules}

"second_image_prompt": the next shot, for the second half of the same sentence. The same rules apply. It shows the next moment or another detail, clearly different from the first image.

"visual_style", in English: 8 to 20 words that describe the look of all images of this video: medium, light, colors, mood. No objects and no camera angles."""

    def _find_problems(self, narrations: list[str], n_scenes: int) -> list[str]:
        """
        Finds what is wrong with the narrations of a storyboard.

        Args:
            narrations (list[str]): The cleaned narrations
            n_scenes (int): The requested number of scenes

        Returns:
            problems (list[str]): Instructions for the next attempt
        """
        problems = []
        # One less is not worth another minute of waiting
        fewest = n_scenes - 1 if n_scenes >= 4 else n_scenes
        if not fewest <= len(narrations) <= n_scenes:
            problems.append(f"There were {len(narrations)} usable scenes instead of {n_scenes}.")
        if len({narration.casefold() for narration in narrations}) < len(narrations):
            problems.append("Several scenes had the same narration.")

        script = join_narrations(narrations)
        if match := CLICHES.search(script):
            problems.append(f'The narration contained the forbidden phrase "{match.group()}".')
        for narration in narrations:
            too_long = max(len(sentence.split()) for sentence in split_sentences(narration))
            if too_long > MAX_SENTENCE_WORDS or _speech_length(narration) > (
                MAX_SENTENCE_LENGTH * len(split_sentences(narration))
            ):
                problems.append(f'This sentence was too long: "{narration}"')
                break

        if not is_in_language(script, self._language):
            problems.append(f"The narration must be in {self._language}, whatever the topic is.")

        return problems

    def write_storyboard(self, topic: str, sentences: int) -> list[StoryScene]:
        """
        Writes the script as scenes, each with the prompt for a matching image.

        Args:
            topic (str): The topic of the video
            sentences (int): The length of the script

        Returns:
            scenes (list[StoryScene]): The scenes

        Raises:
            VideoGenerationError: If the LLM returned nothing usable
        """
        sentences = max(1, int(sentences))
        n_scenes = min(sentences, MAX_SCENES)
        prompt = self._storyboard_prompt(topic, sentences)
        system = self._system("You write and direct short vertical videos that people watch twice.")

        # The fewest problems so far
        best = None
        feedback = ""
        try:
            for _ in range(MAX_STORYBOARD_ATTEMPTS):
                reply = generate_json(prompt + feedback, STORYBOARD_SCHEMA, system=system)
                shots = self._read_shots(reply)
                problems = self._find_problems([narration for narration, _ in shots], n_scenes)

                if shots and (best is None or len(problems) < best[0]):
                    best = (len(problems), shots)
                if shots and not problems:
                    break

                if get_verbose():
                    warning(f"Improving the storyboard: {' '.join(problems)}")
                feedback = "\n\nYour previous storyboard was rejected:\n- " + "\n- ".join(problems)
        except LLMError as e:
            if best is None:
                self._report_fallback("storyboard", e)

        # Far too few scenes are not a video, but one more or less is fine
        if best and n_scenes / 2 <= len(best[1]) <= MAX_SCENES:
            if len(join_narrations([narration for narration, _ in best[1]])) <= MAX_SCRIPT_LENGTH:
                return self._create_scenes(best[1])

        script = self.write_simple_script(topic, sentences)
        return self.illustrate(topic, script)

    def _read_shots(self, reply: dict) -> list[tuple[str, list[str]]]:
        """
        Reads the scenes of a structured reply. Scenes without narration are dropped.

        Args:
            reply (dict): The reply, matching STORYBOARD_SCHEMA

        Returns:
            shots (list[tuple[str, list[str]]]): The narration and one or two image prompts
                of every usable scene
        """
        style = " ".join(clean_script(reply["visual_style"]).split()[:40]) or DEFAULT_STYLE
        shots = []
        for scene in reply["scenes"]:
            narration = clean_narration(scene["narration"])
            if not narration:
                continue

            pictures = [scene["image_prompt"], scene["second_image_prompt"]]
            pictures = [" ".join(picture.split()) for picture in pictures]
            # Without one, the image shows the sentence itself
            pictures = list(dict.fromkeys(filter(None, pictures))) or [narration]
            shots.append((narration, [compose_image_prompt(text, style) for text in pictures]))

        return shots

    def _create_scenes(self, shots: list[tuple[str, list[str]]]) -> list[StoryScene]:
        """
        Creates the scenes of the video. The longest sentences are shown with two images,
        until there are enough images for the length of the script.

        Args:
            shots (list[tuple[str, list[str]]]): See _read_shots

        Returns:
            scenes (list[StoryScene]): The scenes
        """
        n_images = count_images(join_narrations([narration for narration, _ in shots]))
        scenes = [[StoryScene(narration, prompts[0])] for narration, prompts in shots]

        longest_first = sorted(range(len(shots)), key=lambda i: -_speech_length(shots[i][0]))
        for index in longest_first[: max(0, n_images - len(shots))]:
            narration, prompts = shots[index]
            halves = halve(narration)
            if len(prompts) == 2 and halves:
                scenes[index] = [
                    StoryScene(half, prompt) for half, prompt in zip(halves, prompts, strict=True)
                ]

        return [scene for parts in scenes for scene in parts]

    def write_simple_script(self, topic: str, sentences: int) -> str:
        """
        Writes the script with a prompt that small models understand as well.

        Args:
            topic (str): The topic of the video
            sentences (int): The length of the script

        Returns:
            script (str): The script

        Raises:
            VideoGenerationError: If the LLM returned nothing usable
        """
        prompt = f"""
        Generate a script for a video in {sentences} sentences, depending on the subject of the video.

        Get straight to the point, don't start with unnecessary things like, "welcome to this video" or "did you know".
        The first sentence is the most surprising fact. Every other sentence adds a new concrete fact.

        YOU MUST NOT EXCEED THE {sentences} SENTENCES LIMIT. MAKE SURE THE {sentences} SENTENCES ARE SHORT.
        YOU MUST NOT INCLUDE ANY TYPE OF MARKDOWN OR FORMATTING IN THE SCRIPT, NEVER USE A TITLE.
        YOU MUST WRITE THE SCRIPT IN THE LANGUAGE SPECIFIED IN [LANGUAGE].
        ONLY RETURN THE RAW CONTENT OF THE SCRIPT. DO NOT INCLUDE "VOICEOVER", "NARRATOR" OR SIMILAR INDICATORS OF WHAT SHOULD BE SPOKEN AT THE BEGINNING OF EACH PARAGRAPH OR LINE. YOU MUST NOT MENTION THE PROMPT, OR ANYTHING ABOUT THE SCRIPT ITSELF. JUST WRITE THE SCRIPT

        Subject: {topic}
        [LANGUAGE]: {self._language}
        """

        too_long = []

        def clean(reply: str) -> str:
            script = clean_script(reply)
            if len(script) <= MAX_SCRIPT_LENGTH:
                return script
            too_long.append(script)
            return ""

        script = self._ask_until(self._with_persona(prompt), clean, "script")
        if script:
            return script
        if not too_long:
            raise VideoGenerationError("The LLM returned no usable script.")

        warning("The generated script is still too long. Shortening it...")
        script = too_long[-1][:MAX_SCRIPT_LENGTH]
        ends = [match.end() for match in re.finditer(r"[.!?。！？।؟]", script)]
        return script[: ends[-1]] if ends else truncate(script, MAX_SCRIPT_LENGTH - 1)

    def illustrate(self, topic: str, script: str) -> list[StoryScene]:
        """
        Splits a finished script into scenes and writes the image prompts with a simple prompt.

        Args:
            topic (str): The topic of the video
            script (str): The script

        Returns:
            scenes (list[StoryScene]): The scenes
        """
        parts = split_scenes(script) or [script]
        numbered = "\n".join(f"{number}. {part}" for number, part in enumerate(parts, start=1))
        prompt = f"""
        Generate {len(parts)} Image Prompts for AI Image Generation,
        depending on the subject of a video.
        Subject: {topic}

        The image prompts are to be returned as
        a JSON-Array of strings.

        Each Image Prompt is a full sentence in English that shows what is said in the
        part of the script with the same number. Always add the main subject of the video.

        Be emotional and use interesting adjectives to make the
        Image Prompt as detailed as possible.

        YOU MUST ONLY RETURN THE JSON-ARRAY OF STRINGS.
        YOU MUST NOT RETURN ANYTHING ELSE.
        YOU MUST NOT RETURN THE SCRIPT.

        Here is an example of a JSON-Array of strings:
        ["image prompt 1", "image prompt 2", "image prompt 3"]

        This is the script:
        {numbered}
        """

        if get_image_provider() == "pexels":
            prompt = f"""
        Write {len(parts)} searches for a stock photo website, one for each part of the
        script of a video, as a JSON-Array of strings.
        Subject of the video: {topic}

        Each search has 2 to 4 words in English, the main subject first, and finds a photo
        that shows what is said in the part with the same number. All of them are different.

        Return only the JSON-Array, for example: ["honey jar", "bees on honeycomb"]

        This is the script:
        {numbered}
        """

        descriptions = self._ask_until(prompt, parse_image_prompts, "image prompts")
        if not descriptions:
            warning("The LLM returned no image prompts. Using the sentences of the script.")
            descriptions = [f"{topic}: {part}" for part in parts]

        return [
            StoryScene(
                part,
                compose_image_prompt(
                    # A model that cannot count wrote too few
                    descriptions[index]
                    if len(descriptions) >= len(parts)
                    else descriptions[index * len(descriptions) // len(parts)],
                    DEFAULT_STYLE,
                ),
            )
            for index, part in enumerate(parts)
        ]

    # Metadata

    def write_metadata(self, topic: str, script: str) -> dict:
        """
        Writes the title, the description and the tags for a finished script.

        Args:
            topic (str): The topic of the video
            script (str): The script

        Returns:
            metadata (dict): "title", "description" and "tags"
        """
        prompt = f"""Write the title, the description and the tags of this YouTube Short in {self._language}, as JSON.

Topic: {topic}
Script:
{script}

"title": 30 to 70 characters with the usual capitalization of a {self._language} headline. It names the subject and makes people curious, without giving away the ending. It only promises what the script says. No hashtags, no emojis, nothing like "shocking" or "you won't believe".
"description": two or three complete sentences for people who found the video in a search. Do not start with "This video" or "Discover". No hashtags, no links.
"tags": 8 to 12 search terms of one to three words, the most specific ones first, without #."""

        title = description = ""
        tags = []
        feedback = ""
        try:
            for _ in range(2):
                reply = generate_json(prompt + feedback, METADATA_SCHEMA, system=self._system(
                    "You write titles and descriptions for a YouTube channel."
                ))
                title = clean_title(reply["title"]) or title
                description = strip_quotes(re.sub(r"[<>]", "", reply["description"]))
                tags = clean_tags(reply["tags"])
                is_right = is_in_language(f"{title} {description}", self._language)
                if title and is_right and text_length(close_hashtags(title)) <= MAX_TITLE_LENGTH:
                    break
                feedback = (
                    f"\n\nYour previous title had {text_length(title)} characters: {title}\n"
                    f"It must have 30 to 70 characters and be in {self._language}."
                )
        except LLMError as e:
            self._report_fallback("title and description", e)

        if not title:
            title = self._write_simple_title(topic)
        if text_length(close_hashtags(title)) > MAX_TITLE_LENGTH:
            title = truncate_typed(title, MAX_TITLE_LENGTH)
            warning(f"Shortened the title to: {title}")
        if not description:
            description = self._write_simple_description(script)

        tags = tags or clean_tags([self._niche] if len(self._niche.split()) <= 4 else [])
        return {
            "title": title,
            "description": add_hashtags(description, tags),
            "tags": tags,
        }

    def _write_simple_title(self, topic: str) -> str:
        """
        Writes the title with a prompt that small models understand as well.

        Args:
            topic (str): The topic of the video

        Returns:
            title (str): The title, possibly too long
        """
        prompt = f"Please generate a YouTube Video Title for the following subject, including hashtags: {topic}. Write it in the language {self._language}. Only return the title, nothing else. Limit the title under {MAX_TITLE_LENGTH} characters."
        too_long = []

        def clean(reply: str) -> str:
            title = clean_title(reply)
            if text_length(close_hashtags(title)) <= MAX_TITLE_LENGTH:
                return title
            too_long.append(title)
            return ""

        title = self._ask_until(self._with_persona(prompt), clean, "title")
        return title or (too_long[-1] if too_long else clean_title(topic))

    def _write_simple_description(self, script: str) -> str:
        """
        Writes the description with a prompt that small models understand as well.

        Args:
            script (str): The script

        Returns:
            description (str): The description, the script if the LLM returned none
        """
        prompt = f"Please generate a YouTube Video Description for the following script: {script}. Write it in the language {self._language}. Only return the description, nothing else."
        description = self._ask_until(
            self._with_persona(prompt),
            lambda reply: strip_quotes(re.sub(r"[<>]", "", reply)),
            "description",
        )
        if not description:
            warning("The LLM returned no description. Using the script.")
        return description or script


# Timing


def split_words(text: str) -> list[str]:
    """
    Splits a text into the words that are shown as captions. Chinese and Japanese have no
    spaces, every character counts as a word there. Punctuation stays with its word.

    Args:
        text (str): The text

    Returns:
        words (list[str]): The words, each with at least one letter or digit
    """
    words = []
    for chunk in text.split():
        pieces = re.findall(rf"{CJK_PATTERN.pattern}|(?:(?!{CJK_PATTERN.pattern}).)+", chunk)
        for piece in pieces if CJK_PATTERN.search(chunk) else [chunk]:
            if words and not any(character.isalnum() for character in words[-1]):
                # An opening bracket or a dash at the very beginning
                words[-1] += piece
            elif words and not any(character.isalnum() for character in piece):
                is_separate = piece == chunk
                words[-1] += f" {piece}" if is_separate else piece
            else:
                words.append(piece)

    return [word for word in words if any(character.isalnum() for character in word)]


def _normalize(word: str) -> str:
    """
    Gets what two spellings of the same word have in common.

    Args:
        word (str): The word

    Returns:
        key (str): Lowercase letters and digits
    """
    word = unicodedata.normalize("NFKC", word).casefold()
    return "".join(c for c in word if c.isalnum() or unicodedata.category(c).startswith("M"))


def _spread(
    keys: list[str], spans: list[tuple[float, float, float]]
) -> list[tuple[float, float]]:
    """
    Distributes words over the time in which something was said, by their length.

    Args:
        keys (list[str]): The normalized words
        spans (list[tuple[float, float, float]]): Start, end and length of what was heard

    Returns:
        times (list[tuple[float, float]]): Start and end of every word
    """
    total_heard = sum(length for _, _, length in spans)

    def time_at(fraction: float, is_start: bool) -> float:
        position = fraction * total_heard
        for index, (start, end, length) in enumerate(spans):
            is_last = index == len(spans) - 1
            # A word starts after a pause and ends before it
            if is_last or position < length - 1e-6 or (not is_start and position <= length + 1e-6):
                return start + (end - start) * min(1.0, max(0.0, position / length))
            position -= length
        return spans[-1][1]

    total = sum(max(1, len(key)) for key in keys)
    times = []
    done = 0
    for key in keys:
        begin, done = done, done + max(1, len(key))
        times.append((time_at(begin / total, True), time_at(done / total, False)))

    return times


def align_words(
    words: list[str], heard: list[tuple[float, float, str]], duration: float
) -> list[tuple[float, float, str]]:
    """
    Finds out when every word of the script is spoken. The script is the truth: words that
    were misheard, joined or missed get their time from what was heard around them.

    Args:
        words (list[str]): The words of the script, see split_words
        heard (list[tuple[float, float, str]]): Start and end in seconds and the text of
            what a speech recognition heard or a voice reported. Empty to estimate all times.
        duration (float): The duration of the voiceover in seconds

    Returns:
        timed (list[tuple[float, float, str]]): Start, end and text of every word of the
            script, in order and without overlaps
    """
    keys = [_normalize(word) for word in words]

    # Several words can be reported as one
    pieces = []
    for start, end, text in heard:
        found = [key for key in map(_normalize, split_words(text)) if key]
        start = min(max(0.0, start), duration)
        end = min(max(start, end), duration)
        if len(found) > 1:
            span = [(start, end, 1.0)]
            pieces += [(*times, key) for times, key in zip(_spread(found, span), found, strict=True)]
        elif found:
            pieces.append((start, end, found[0]))
    pieces.sort(key=lambda piece: piece[0])

    times: list[tuple[float, float]] = []
    matcher = SequenceMatcher(None, keys, [key for _, _, key in pieces], autojunk=False)
    for tag, first, last, heard_first, heard_last in matcher.get_opcodes():
        missing = keys[first:last]
        spoken = pieces[heard_first:heard_last]
        if tag == "equal" or (missing and len(missing) == len(spoken)):
            times += [(start, end) for start, end, _ in spoken]
        elif missing and spoken:
            times += _spread(missing, [(start, end, len(key)) for start, end, key in spoken])
        elif missing:
            # Nothing was heard, so it is in the gap
            gap_start = pieces[heard_first - 1][1] if heard_first else 0.0
            gap_end = pieces[heard_first][0] if heard_first < len(pieces) else duration
            times += _spread(missing, [(gap_start, max(gap_start, gap_end), 1.0)])

    return _remove_overlaps(times, words, duration)


def _remove_overlaps(
    times: list[tuple[float, float]], words: list[str], duration: float
) -> list[tuple[float, float, str]]:
    """
    Puts words in order and gives every word a visible duration.

    Args:
        times (list[tuple[float, float]]): Start and end of every word
        words (list[str]): The words
        duration (float): The duration of the voiceover in seconds

    Returns:
        timed (list[tuple[float, float, str]]): Start, end and text of every word
    """
    shortest = min(MIN_WORD_DURATION, duration / max(1, len(words)))
    starts = []
    earliest = 0.0
    for start, _ in times:
        starts.append(max(start, earliest))
        earliest = starts[-1] + shortest

    # The last words must still fit in
    latest = duration - shortest
    for index in range(len(starts) - 1, -1, -1):
        starts[index] = max(0.0, min(starts[index], latest))
        latest = starts[index] - shortest

    timed = []
    for index, (_, end) in enumerate(times):
        following = starts[index + 1] if index + 1 < len(starts) else duration
        end = min(max(end, starts[index] + shortest), following)
        timed.append((starts[index], end, words[index]))

    return timed


def time_scenes(
    scenes: list[StoryScene], heard: list[tuple[float, float, str]], duration: float
) -> list[tuple[float, float, str]]:
    """
    Sets when every scene is shown, so that the image changes with the narration.

    Args:
        scenes (list[StoryScene]): The scenes, their times are changed in place
        heard (list[tuple[float, float, str]]): See align_words
        duration (float): The duration of the voiceover in seconds

    Returns:
        words (list[tuple[float, float, str]]): Start, end and text of every word of the script
    """
    counts = [len(split_words(scene.narration)) for scene in scenes]
    words = [word for scene in scenes for word in split_words(scene.narration)]
    timed = align_words(words, heard, duration)

    position = 0
    start = 0.0
    for index, scene in enumerate(scenes):
        position += counts[index]
        end = duration
        if index + 1 < len(scenes) and 0 < position < len(timed):
            last_end, next_start = timed[position - 1][1], timed[position][0]
            end = max(last_end, next_start - SCENE_LEAD)
        scene.start, scene.end = start, max(start, end)
        start = scene.end

    return timed
