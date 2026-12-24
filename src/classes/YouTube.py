import re
import os
import sys
import json
import math
import time
import base64
import requests
import unicodedata
import numpy as np
import assemblyai as aai

from io import BytesIO
from uuid import uuid4
from typing import Callable, List
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from termcolor import colored
from PIL import Image, ImageFont, ImageOps
from moviepy import (
    AudioFileClip,
    CompositeAudioClip,
    CompositeVideoClip,
    ImageClip,
    TextClip,
    afx,
    concatenate_videoclips,
)
from moviepy.video.tools.subtitles import SubtitlesClip, file_to_subtitles
from selenium import webdriver
from selenium.common.exceptions import (
    ElementClickInterceptedException,
    ElementNotInteractableException,
    StaleElementReferenceException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.remote.webelement import WebElement
from selenium.webdriver.support.ui import WebDriverWait

from .Tts import TTS
from browser import create_firefox, quit_browser
from cache import get_account, update_account
from config import (
    ROOT_DIR,
    equalize_subtitles,
    get_assemblyai_api_key,
    get_font,
    get_fonts_dir,
    get_is_for_kids,
    get_nanobanana2_api_base_url,
    get_nanobanana2_api_key,
    get_nanobanana2_aspect_ratio,
    get_nanobanana2_model,
    get_script_sentence_length,
    get_stt_provider,
    get_threads,
    get_verbose,
    get_whisper_compute_type,
    get_whisper_device,
    get_whisper_model,
)
from constants import (
    YOUTUBE_DESCRIPTION_SELECTOR,
    YOUTUBE_DONE_BUTTON_ID,
    YOUTUBE_FILE_INPUT_SELECTOR,
    YOUTUBE_MADE_FOR_KIDS_NAME,
    YOUTUBE_NEXT_BUTTON_ID,
    YOUTUBE_NOT_MADE_FOR_KIDS_NAME,
    YOUTUBE_PUBLISH_ANYWAY_SELECTOR,
    YOUTUBE_STUDIO_URL,
    YOUTUBE_SUGGESTION_SELECTOR,
    YOUTUBE_TEXTBOX_ID,
    YOUTUBE_TITLE_SELECTOR,
    YOUTUBE_UPLOAD_ERROR_SELECTOR,
    YOUTUBE_UPLOAD_PROGRESS_SELECTOR,
    YOUTUBE_VIDEO_LINK_SELECTOR,
    YOUTUBE_VIDEO_ROW_SELECTOR,
    YOUTUBE_VISIBILITY_NAME,
)
from llm_provider import EmptyReplyError, generate_text
from status import error, info, success, warning
from utils import build_url, choose_random_song, get_temp_file_prefix

# LLM replies that cannot be used are requested again, but not forever
MAX_LLM_ATTEMPTS = 3

# Limits of YouTube
MAX_TITLE_LENGTH = 100
MAX_DESCRIPTION_LENGTH = 5000
MAX_SCRIPT_LENGTH = 5000

# About 3.5 seconds of speech per image
SCRIPT_CHARACTERS_PER_IMAGE = 50
MAX_IMAGES = 10

# Rate limits of the image API
IMAGE_MAX_ATTEMPTS = 5
IMAGE_RETRY_BASE_DELAY = 4.0
IMAGE_RETRY_MAX_DELAY = 60.0
IMAGE_RETRY_STATUS_CODES = {429, 500, 502, 503, 504}
IMAGE_MAX_FAILURES_IN_A_ROW = 3

VIDEO_SIZE = (1080, 1920)
VIDEO_FPS = 30
MUSIC_VOLUME = 0.1

# Characters of languages that are written without spaces
CJK_PATTERN = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]")

SUBTITLE_MAX_CHARS = 10
# Seconds. Words with a longer pause in between are not shown together.
SUBTITLE_MAX_GAP = 0.4
SUBTITLE_MIN_DURATION = 0.1
SUBTITLE_FONT_SIZE = 100
SUBTITLE_STROKE_WIDTH = 5
SUBTITLE_MAX_WIDTH = 960
# Looked up in the font folders of the system if the configured font lacks a letter
SUBTITLE_FALLBACK_FONTS = [
    "NotoSans-Bold.ttf",
    "DejaVuSans-Bold.ttf",
    "LiberationSans-Bold.ttf",
    "arialbd.ttf",
    "Arial Bold.ttf",
    "NotoSansCJK-Bold.ttc",
    "YuGothB.ttc",
    "msyhbd.ttc",
    "malgunbd.ttf",
    "Arial Unicode.ttf",
]

# Seconds to wait for YouTube Studio
STUDIO_TIMEOUT = 60
UPLOAD_TIMEOUT = 30 * 60


class VideoGenerationError(RuntimeError):
    """
    Raised when no video could be generated. The message tells the user why.
    """


class ImageGenerationError(VideoGenerationError):
    """
    Raised when an image could not be generated.
    """

    def __init__(self, message: str, is_permanent: bool = False) -> None:
        """
        Constructor for ImageGenerationError Class.

        Args:
            message (str): The reason
            is_permanent (bool): True if other images would fail for the same reason

        Returns:
            None
        """
        super().__init__(message)
        self.is_permanent = is_permanent


class UploadError(RuntimeError):
    """
    Raised when YouTube Studio did not accept the video.
    """


def _length(text: str) -> int:
    """
    Gets the length of a text the way websites count it, where an emoji counts as two.

    Args:
        text (str): The text

    Returns:
        length (int): The length in UTF-16 code units
    """
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def _truncate(text: str, limit: int) -> str:
    """
    Shortens a text at a word boundary.

    Args:
        text (str): The text
        limit (int): The maximum length

    Returns:
        text (str): The text, at most as long as the limit
    """
    if _length(text) <= limit:
        return text

    end = min(limit, len(text))
    while _length(text[:end]) > limit:
        end -= 1

    if not text[end].isspace():
        # Text without spaces (e.g. Japanese) can only be cut between characters
        boundary = max((i for i in range(end) if text[i].isspace()), default=0)
        if boundary >= end // 2:
            end = boundary

    return text[:end].rstrip(" \t\r\n,;:-–—|&#")


def _close_hashtags(text: str) -> str:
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


def _truncate_typed(text: str, limit: int) -> str:
    """
    Shortens a text so that it is not too long either with the spaces that are typed
    after hashtags.

    Args:
        text (str): The text
        limit (int): The maximum length of the typed text

    Returns:
        text (str): The shortened text, without these spaces
    """
    shortened = _truncate(text, limit)
    allowed = limit
    while (excess := _length(_close_hashtags(shortened)) - limit) > 0:
        allowed -= excess
        shortened = _truncate(text, allowed)

    return shortened


def _strip_quotes(text: str) -> str:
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


class YouTube:
    """
    Class for YouTube Automation.

    Steps to create a YouTube Short:
    1. Generate a topic [DONE]
    2. Generate a script [DONE]
    3. Generate metadata (Title, Description, Tags) [DONE]
    4. Generate AI Image Prompts [DONE]
    4. Generate Images based on generated Prompts [DONE]
    5. Convert Text-to-Speech [DONE]
    6. Show images each for n seconds, n: Duration of TTS / Amount of images [DONE]
    7. Combine Concatenated Images with the Text-to-Speech [DONE]
    """

    def __init__(
        self,
        account_uuid: str,
        account_nickname: str,
        fp_profile_path: str,
        niche: str,
        language: str,
        channel_id: str | None = None,
    ) -> None:
        """
        Constructor for YouTube Class. Firefox is only started once it is needed.

        Args:
            account_uuid (str): The unique identifier for the YouTube account.
            account_nickname (str): The nickname for the YouTube account.
            fp_profile_path (str): Path to the firefox profile that is logged into the specificed YouTube Account.
            niche (str): The niche of the provided YouTube Channel.
            language (str): The language of the Automation.
            channel_id (str | None): The channel to upload to. None uses the default channel of the account.

        Returns:
            None
        """
        self._account_uuid: str = account_uuid
        self._account_nickname: str = account_nickname
        self._fp_profile_path: str = fp_profile_path
        self._niche: str = niche
        self._language: str = language
        self._configured_channel_id: str | None = (channel_id or "").strip() or None

        self._browser: webdriver.Firefox | None = None

        self.channel_id: str | None = self._configured_channel_id
        self.uploaded_video_url: str | None = None
        self._reset()

    def _reset(self) -> None:
        """
        Forgets the previous video, its temporary files may not exist anymore.

        Returns:
            None
        """
        self.subject: str = ""
        self.script: str = ""
        self.metadata: dict = {}
        self.image_prompts: List[str] = []
        self.images: List[str] = []
        self.tts_path: str | None = None
        self.video_path: str | None = None

    @property
    def niche(self) -> str:
        """
        Getter Method for the niche.

        Returns:
            niche (str): The niche
        """
        return self._niche

    @property
    def language(self) -> str:
        """
        Getter Method for the language to use.

        Returns:
            language (str): The language
        """
        return self._language

    @property
    def browser(self) -> webdriver.Firefox:
        """
        Getter Method for the browser. Starts Firefox on first use.

        Returns:
            browser (webdriver.Firefox): The browser
        """
        if self._browser is None:
            self._browser = create_firefox(self._fp_profile_path)

        return self._browser

    def quit(self) -> None:
        """
        Closes the browser, if it is running.

        Returns:
            None
        """
        browser, self._browser = self._browser, None
        quit_browser(browser)

    def _temp_path(self, extension: str) -> str:
        """
        Gets the path for a new temporary file in .mp.

        Args:
            extension (str): The file extension, without dot

        Returns:
            path (str): Absolute path of a file that does not exist yet
        """
        directory = os.path.join(ROOT_DIR, ".mp")
        os.makedirs(directory, exist_ok=True)

        return os.path.join(directory, f"{get_temp_file_prefix()}{uuid4()}.{extension}")

    def generate_response(self, prompt: str, model_name: str | None = None) -> str:
        """
        Generates an LLM Response based on a prompt and the user-provided model.

        Args:
            prompt (str): The prompt to use in the text generation.

        Returns:
            response (str): The generated AI Repsonse.
        """
        return generate_text(prompt, model_name=model_name)

    def _try_response(self, prompt: str) -> str:
        """
        Generates an LLM Response that the caller requests again if it is not usable.

        Args:
            prompt (str): The prompt to use in the text generation.

        Returns:
            response (str): The generated AI Response, empty if the model wrote nothing
        """
        try:
            return self.generate_response(prompt)
        except EmptyReplyError:
            return ""

    def generate_topic(self) -> str:
        """
        Generates a topic based on the YouTube Channel niche.

        Returns:
            topic (str): The generated topic.
        """
        prompt = f"Please generate a specific video idea that takes about the following topic: {self.niche}. Make it exactly one sentence. Only return the topic, nothing else."

        topic = ""
        for _ in range(MAX_LLM_ATTEMPTS):
            completion = self._try_response(prompt)
            topic = _strip_quotes(" ".join(completion.replace("*", "").split()))
            if topic:
                break

            if get_verbose():
                warning("Generated Topic is empty. Retrying...")
        else:
            raise VideoGenerationError("The LLM returned no usable topic.")

        self.subject = topic

        return topic

    def _clean_script(self, text: str) -> str:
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

        return _strip_quotes(script)

    def generate_script(self) -> str:
        """
        Generate a script for a video, depending on the subject of the video, the number of paragraphs, and the AI model.

        Returns:
            script (str): The script of the video.
        """
        sentence_length = get_script_sentence_length()
        prompt = f"""
        Generate a script for a video in {sentence_length} sentences, depending on the subject of the video.

        The script is to be returned as a string with the specified number of paragraphs.

        Here is an example of a string:
        "This is an example string."

        Do not under any circumstance reference this prompt in your response.

        Get straight to the point, don't start with unnecessary things like, "welcome to this video".

        Obviously, the script should be related to the subject of the video.
        
        YOU MUST NOT EXCEED THE {sentence_length} SENTENCES LIMIT. MAKE SURE THE {sentence_length} SENTENCES ARE SHORT.
        YOU MUST NOT INCLUDE ANY TYPE OF MARKDOWN OR FORMATTING IN THE SCRIPT, NEVER USE A TITLE.
        YOU MUST WRITE THE SCRIPT IN THE LANGUAGE SPECIFIED IN [LANGUAGE].
        ONLY RETURN THE RAW CONTENT OF THE SCRIPT. DO NOT INCLUDE "VOICEOVER", "NARRATOR" OR SIMILAR INDICATORS OF WHAT SHOULD BE SPOKEN AT THE BEGINNING OF EACH PARAGRAPH OR LINE. YOU MUST NOT MENTION THE PROMPT, OR ANYTHING ABOUT THE SCRIPT ITSELF. ALSO, NEVER TALK ABOUT THE AMOUNT OF PARAGRAPHS OR LINES. JUST WRITE THE SCRIPT
        
        Subject: {self.subject}
        Language: {self.language}
        """

        script = ""
        for _ in range(MAX_LLM_ATTEMPTS):
            script = self._clean_script(self._try_response(prompt)) or script

            if script and len(script) <= MAX_SCRIPT_LENGTH:
                break

            if get_verbose():
                warning(
                    f"Generated Script is {'too long' if script else 'empty'}. Retrying..."
                )

        if not script:
            raise VideoGenerationError("The LLM returned no usable script.")

        if len(script) > MAX_SCRIPT_LENGTH:
            warning("Generated Script is still too long. Shortening it...")
            script = script[:MAX_SCRIPT_LENGTH]
            ends = [match.end() for match in re.finditer(r"[.!?。！？।؟]", script)]
            script = script[: ends[-1]] if ends else _truncate(script, MAX_SCRIPT_LENGTH - 1)

        self.script = script

        return script

    def _clean_title(self, text: str) -> str:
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

        return _strip_quotes(title)

    def generate_metadata(self) -> dict:
        """
        Generates Video metadata for the to-be-uploaded YouTube Short (Title, Description).

        Returns:
            metadata (dict): The generated metadata.
        """
        prompt = f"Please generate a YouTube Video Title for the following subject, including hashtags: {self.subject}. Only return the title, nothing else. Limit the title under {MAX_TITLE_LENGTH} characters."

        title = ""
        for _ in range(MAX_LLM_ATTEMPTS):
            title = self._clean_title(self._try_response(prompt)) or title

            if title and _length(_close_hashtags(title)) <= MAX_TITLE_LENGTH:
                break

            if get_verbose():
                warning(
                    f"Generated Title is {'too long' if title else 'empty'}. Retrying..."
                )
        else:
            title = _truncate_typed(
                title or self._clean_title(self.subject), MAX_TITLE_LENGTH
            )
            warning(f"Shortened the title to: {title}")

        prompt = f"Please generate a YouTube Video Description for the following script: {self.script}. Only return the description, nothing else."

        description = ""
        for _ in range(MAX_LLM_ATTEMPTS):
            description = _strip_quotes(re.sub(r"[<>]", "", self._try_response(prompt)))
            if description:
                break

            if get_verbose():
                warning("Generated Description is empty. Retrying...")
        else:
            warning("The LLM returned no description. Using the script.")
            description = self.script

        self.metadata = {
            "title": title,
            "description": _truncate_typed(description, MAX_DESCRIPTION_LENGTH),
        }

        return self.metadata

    def _parse_image_prompts(self, completion: str) -> List[str]:
        """
        Extracts the image prompts from an LLM reply. The JSON array may be wrapped in an
        object, in Markdown or in text, and it may be slightly broken.

        Args:
            completion (str): The LLM reply

        Returns:
            image_prompts (List[str]): The image prompts, empty if there are none
        """

        def collect(value: object) -> List[str]:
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
        return [_strip_quotes(item.replace("**", "").rstrip(",")) for item in items]

    def generate_prompts(self) -> List[str]:
        """
        Generates AI Image Prompts based on the provided Video Script.

        Returns:
            image_prompts (List[str]): Generated List of image prompts.
        """
        n_prompts = math.ceil(len(self.script) / SCRIPT_CHARACTERS_PER_IMAGE)
        n_prompts = max(1, min(n_prompts, MAX_IMAGES))

        prompt = f"""
        Generate {n_prompts} Image Prompts for AI Image Generation,
        depending on the subject of a video.
        Subject: {self.subject}

        The image prompts are to be returned as
        a JSON-Array of strings.

        Each search term should consist of a full sentence,
        always add the main subject of the video.

        Be emotional and use interesting adjectives to make the
        Image Prompt as detailed as possible.

        YOU MUST ONLY RETURN THE JSON-ARRAY OF STRINGS.
        YOU MUST NOT RETURN ANYTHING ELSE.
        YOU MUST NOT RETURN THE SCRIPT.

        The search terms must be related to the subject of the video.
        Here is an example of a JSON-Array of strings:
        ["image prompt 1", "image prompt 2", "image prompt 3"]

        For context, here is the full text:
        {self.script}
        """

        image_prompts = []
        for _ in range(MAX_LLM_ATTEMPTS):
            image_prompts = self._parse_image_prompts(self._try_response(prompt))
            if image_prompts:
                break

            if get_verbose():
                warning("Failed to generate Image Prompts. Retrying...")
        else:
            warning("The LLM returned no Image Prompts. Using the sentences of the script.")
            sentences = re.split(r"(?<=[.!?])\s+|(?<=[。！？।؟])\s*", self.script)
            image_prompts = [
                f"{self.subject}: {sentence.strip()}" for sentence in sentences if sentence.strip()
            ] or [self.subject]

        self.image_prompts = image_prompts[:n_prompts]

        if get_verbose():
            info(f" => Generated Image Prompts: {self.image_prompts}")
        success(f"Generated {len(self.image_prompts)} Image Prompts.")

        return self.image_prompts

    def _persist_image(self, image_bytes: bytes, provider_label: str) -> str:
        """
        Writes generated image bytes to a PNG file in .mp.

        Args:
            image_bytes (bytes): Image payload
            provider_label (str): Label for logging

        Returns:
            path (str): Absolute image path
        """
        image_path = self._temp_path("png")

        try:
            with Image.open(BytesIO(image_bytes)) as image:
                image.convert("RGB").save(image_path, "PNG")
        except Exception as e:
            raise ImageGenerationError(f"{provider_label} returned an unusable image: {e}") from e

        if get_verbose():
            info(f' => Wrote image from {provider_label} to "{image_path}"')

        self.images.append(image_path)
        return image_path

    def _get_requested_delay(self, response: requests.Response) -> float:
        """
        Gets how long the image API asks to wait before the next request.

        Args:
            response (requests.Response): The error response

        Returns:
            delay (float): Seconds to wait, 0 if the response does not tell
        """
        header = response.headers.get("Retry-After", "").strip()
        if re.fullmatch(r"\d+(\.\d+)?", header):
            return float(header)
        if header:
            try:
                retry_at = parsedate_to_datetime(header)
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
                return max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds())
            except ValueError:
                pass

        # The Gemini API sends {"error": {"details": [{"retryDelay": "34s"}]}} instead
        match = re.search(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', response.text)
        return float(match.group(1)) if match else 0.0

    def _get_error_message(self, response: requests.Response) -> str:
        """
        Gets a readable message from an error response of the image API.

        Args:
            response (requests.Response): The error response

        Returns:
            message (str): Status code and message
        """
        try:
            message = str(response.json()["error"]["message"])
        except (ValueError, KeyError, TypeError):
            message = response.text or response.reason or ""

        return f"HTTP {response.status_code} {' '.join(message.split())[:300]}".strip()

    def _request_image(self, endpoint: str, headers: dict, payload: dict) -> dict:
        """
        Sends a request to the image API. Rate limits, server errors and connection
        problems are retried with an increasing delay.

        Args:
            endpoint (str): The URL
            headers (dict): The request headers
            payload (dict): The request body

        Returns:
            body (dict): The parsed response
        """
        for attempt in range(1, IMAGE_MAX_ATTEMPTS + 1):
            delay = min(IMAGE_RETRY_BASE_DELAY * 2 ** (attempt - 1), IMAGE_RETRY_MAX_DELAY)

            try:
                response = requests.post(
                    endpoint, headers=headers, json=payload, timeout=(15, 180)
                )
            except (
                requests.ConnectionError,
                requests.Timeout,
                requests.exceptions.ChunkedEncodingError,
            ) as e:
                reason = f"no response ({type(e).__name__})"
                is_rate_limited = False
            except requests.RequestException as e:
                raise ImageGenerationError(
                    f"Nano Banana 2 API request failed: {e}", is_permanent=True
                ) from e
            else:
                if response.ok:
                    try:
                        return response.json()
                    except ValueError as e:
                        raise ImageGenerationError(
                            "Nano Banana 2 API returned an invalid response"
                        ) from e

                reason = self._get_error_message(response)
                is_rate_limited = response.status_code == 429

                if response.status_code not in IMAGE_RETRY_STATUS_CODES:
                    raise ImageGenerationError(
                        f"Nano Banana 2 API: {reason}",
                        is_permanent=response.status_code in (401, 403, 404),
                    )

                requested_delay = self._get_requested_delay(response)
                if requested_delay > IMAGE_RETRY_MAX_DELAY:
                    raise ImageGenerationError(
                        f"Nano Banana 2 API: {reason} (try again in {requested_delay:.0f} seconds)",
                        is_permanent=True,
                    )
                delay = max(delay, requested_delay)

            if attempt == IMAGE_MAX_ATTEMPTS:
                break

            warning(
                f"Nano Banana 2 API: {reason}. Retrying in {delay:.0f} seconds "
                f"({attempt}/{IMAGE_MAX_ATTEMPTS})..."
            )
            time.sleep(delay)

        raise ImageGenerationError(
            f"Nano Banana 2 API: {reason} (gave up after {IMAGE_MAX_ATTEMPTS} attempts)",
            is_permanent=is_rate_limited,
        )

    def generate_image_nanobanana2(self, prompt: str) -> str:
        """
        Generates an AI Image using Nano Banana 2 API (Gemini image API).

        Args:
            prompt (str): Prompt for image generation

        Returns:
            path (str): The path to the generated image.

        Raises:
            ImageGenerationError: If the API returned no image
        """
        print(f"Generating Image using Nano Banana 2 API: {prompt}")

        api_key = get_nanobanana2_api_key()
        if not api_key:
            raise ImageGenerationError(
                "nanobanana2_api_key is not configured. Set it in config.json, or set the "
                "environment variable GEMINI_API_KEY.",
                is_permanent=True,
            )

        base_url = get_nanobanana2_api_base_url().rstrip("/")
        body = self._request_image(
            f"{base_url}/models/{get_nanobanana2_model()}:generateContent",
            {"x-goog-api-key": api_key, "Content-Type": "application/json"},
            {
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {
                    "responseModalities": ["IMAGE"],
                    "imageConfig": {"aspectRatio": get_nanobanana2_aspect_ratio()},
                },
            },
        )

        for candidate in body.get("candidates") or []:
            # Blocked candidates have no content
            content = candidate.get("content") or {}
            for part in content.get("parts") or []:
                inline_data = part.get("inlineData") or part.get("inline_data") or {}
                mime_type = inline_data.get("mimeType") or inline_data.get("mime_type") or ""
                if inline_data.get("data") and str(mime_type).startswith("image/"):
                    try:
                        image_bytes = base64.b64decode(inline_data["data"])
                    except ValueError as e:
                        raise ImageGenerationError(
                            f"Nano Banana 2 API returned an unusable image: {e}"
                        ) from e
                    return self._persist_image(image_bytes, "Nano Banana 2 API")

        if get_verbose():
            warning(f"Nano Banana 2 did not return an image payload. Response: {body}")
        raise ImageGenerationError("Nano Banana 2 API returned no image for this prompt")

    def generate_image(self, prompt: str) -> str:
        """
        Generates an AI Image based on the given prompt using Nano Banana 2.

        Args:
            prompt (str): Reference for image generation

        Returns:
            path (str): The path to the generated image.

        Raises:
            ImageGenerationError: If no image could be generated
        """
        return self.generate_image_nanobanana2(prompt)

    def generate_images(self) -> List[str]:
        """
        Generates the images for all image prompts. Single failures are skipped.

        Returns:
            images (List[str]): The paths to the generated images

        Raises:
            VideoGenerationError: If there is not a single image
        """
        reason = "there are no image prompts"
        failures_in_a_row = 0

        for prompt in self.image_prompts:
            try:
                self.generate_image(prompt)
                failures_in_a_row = 0
            except ImageGenerationError as e:
                reason = str(e)
                failures_in_a_row += 1
                warning(f"Failed to generate image: {reason}")

                if e.is_permanent or failures_in_a_row == IMAGE_MAX_FAILURES_IN_A_ROW:
                    break

        if not self.images:
            raise VideoGenerationError(f"No images could be generated: {reason}")

        if len(self.images) < len(self.image_prompts):
            warning(
                f"Continuing with {len(self.images)} of {len(self.image_prompts)} images."
            )

        return self.images

    def generate_script_to_speech(self, tts_instance: TTS) -> str:
        """
        Converts the generated script into Speech using KittenTTS and returns the path to the wav file.

        Args:
            tts_instance (tts): Instance of TTS Class.

        Returns:
            path_to_wav (str): Path to generated audio (WAV Format).
        """
        path = self._temp_path("wav")

        self.script = self._clean_script(self.script)

        tts_instance.synthesize(self.script, path)

        self.tts_path = path

        if get_verbose():
            info(f' => Wrote TTS to "{path}"')

        return path

    def add_video(self, video: dict) -> None:
        """
        Adds a video to the cache.

        Args:
            video (dict): The video to add

        Returns:
            None
        """
        update_account(
            "youtube",
            self._account_uuid,
            lambda account: account.setdefault("videos", []).append(video),
        )

    def generate_subtitles(self, audio_path: str) -> str:
        """
        Generates subtitles for the audio using the configured STT provider.

        Args:
            audio_path (str): The path to the audio file.

        Returns:
            path (str): The path to the generated SRT File.
        """
        provider = str(get_stt_provider() or "local_whisper").lower()

        if provider == "local_whisper":
            return self.generate_subtitles_local_whisper(audio_path)

        if provider == "third_party_assemblyai":
            return self.generate_subtitles_assemblyai(audio_path)

        warning(f"Unknown stt_provider '{provider}'. Falling back to local_whisper.")
        return self.generate_subtitles_local_whisper(audio_path)

    def _write_srt(self, subtitles: str) -> str:
        """
        Writes subtitles to a file in .mp.

        Args:
            subtitles (str): Subtitles in SRT format

        Returns:
            path (str): Path to SRT file
        """
        srt_path = self._temp_path("srt")

        with open(srt_path, "w", encoding="utf-8") as file:
            # Without a blank line at the end, MoviePy drops the last subtitle
            file.write(subtitles.strip() + "\n\n")

        return srt_path

    def _group_words(self, words: List[tuple[float, float, str]]) -> List[tuple[float, float, str]]:
        """
        Joins spoken words to subtitles that are short enough to be shown at once.

        Args:
            words (List[tuple[float, float, str]]): Start and end in seconds and the text of
                every word. A word that is separated from the previous one starts with a space.

        Returns:
            subtitles (List[tuple[float, float, str]]): Start, end and text of every subtitle
        """
        groups = []
        for start, end, text in words:
            if not text.strip():
                continue

            if groups:
                _, last_end, last_text = groups[-1]
                joined = last_text + text
                if (
                    len(joined.strip()) <= SUBTITLE_MAX_CHARS
                    and start - last_end < SUBTITLE_MAX_GAP
                ):
                    groups[-1][1:] = [max(last_end, end), joined]
                    continue

            groups.append([start, end, text])

        subtitles = []
        earliest_start = 0.0
        for index, (start, end, text) in enumerate(groups):
            # The timestamps of short words can be empty, they would never be visible
            start = max(start, earliest_start)
            end = earliest_start = max(end, start + SUBTITLE_MIN_DURATION)

            if index + 1 < len(groups):
                next_start = groups[index + 1][0]
                if 0 < next_start - end < SUBTITLE_MAX_GAP:
                    # Do not flicker between two words
                    end = next_start

            subtitles.append((start, end, text.strip()))

        return subtitles

    def _compose_srt(self, subtitles: List[tuple[float, float, str]]) -> str:
        """
        Creates the content of an SRT file.

        Args:
            subtitles (List[tuple[float, float, str]]): Start, end and text of every subtitle

        Returns:
            subtitles (str): Subtitles in SRT format
        """
        return "\n\n".join(
            f"{number}\n{self._format_srt_timestamp(start)} --> "
            f"{self._format_srt_timestamp(end)}\n{text}"
            for number, (start, end, text) in enumerate(subtitles, start=1)
        )

    def generate_subtitles_assemblyai(self, audio_path: str) -> str:
        """
        Generates subtitles using AssemblyAI.

        Args:
            audio_path (str): Audio file path

        Returns:
            path (str): Path to SRT file
        """
        api_key = get_assemblyai_api_key()
        if not api_key:
            raise RuntimeError("assembly_ai_api_key is not configured")

        aai.settings.api_key = api_key
        config = aai.TranscriptionConfig()
        transcriber = aai.Transcriber(config=config)
        transcript = transcriber.transcribe(audio_path)

        if transcript.status == aai.TranscriptStatus.error:
            raise RuntimeError(f"AssemblyAI could not transcribe the audio: {transcript.error}")

        # Exporting an empty transcript is an error
        if not (transcript.text or "").strip():
            raise RuntimeError("AssemblyAI found no speech in the audio")

        if transcript.words:
            # Milliseconds. Chinese and Japanese are written without spaces.
            words = [
                (
                    word.start / 1000,
                    word.end / 1000,
                    word.text if CJK_PATTERN.search(word.text) else f" {word.text}",
                )
                for word in transcript.words
            ]
            return self._write_srt(self._compose_srt(self._group_words(words)))

        return self._write_srt(transcript.export_subtitles_srt())

    def _format_srt_timestamp(self, seconds: float) -> str:
        """
        Formats a timestamp in seconds to SRT format.

        Args:
            seconds (float): Seconds

        Returns:
            ts (str): HH:MM:SS,mmm
        """
        total_millis = max(0, int(round(seconds * 1000)))
        hours = total_millis // 3600000
        minutes = (total_millis % 3600000) // 60000
        secs = (total_millis % 60000) // 1000
        millis = total_millis % 1000
        return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"

    def generate_subtitles_local_whisper(self, audio_path: str) -> str:
        """
        Generates subtitles using local Whisper (faster-whisper).

        Args:
            audio_path (str): Audio file path

        Returns:
            path (str): Path to SRT file
        """
        try:
            from faster_whisper import WhisperModel
        except ImportError:
            error(
                "Local STT selected but 'faster-whisper' is not installed. "
                "Install it or switch stt_provider to third_party_assemblyai."
            )
            raise

        def transcribe(device: str, compute_type: str) -> list:
            model = WhisperModel(get_whisper_model(), device=device, compute_type=compute_type)
            segments, _ = model.transcribe(audio_path, vad_filter=True, word_timestamps=True)
            return list(segments)

        device, compute_type = get_whisper_device(), get_whisper_compute_type()
        try:
            segments = transcribe(device, compute_type)
        except (RuntimeError, ValueError) as e:
            if (device, compute_type) == ("cpu", "int8"):
                raise
            # "auto" picks every NVIDIA GPU, but the CUDA libraries are often not installed
            warning(f"Whisper failed on device '{device}' ({e}). Using the CPU instead.")
            segments = transcribe("cpu", "int8")

        # The timestamps of a whole segment are not enough: subtitles would run ahead of the
        # voice, because pauses within a segment are unknown
        words = []
        for segment in segments:
            if segment.words:
                words += [(word.start, word.end, word.word) for word in segment.words]
            else:
                words.append((segment.start, segment.end, f" {segment.text.strip()}"))

        subtitles = self._group_words(words)
        if not subtitles:
            raise RuntimeError("Whisper found no speech in the audio")

        return self._write_srt(self._compose_srt(subtitles))

    def _load_subtitles(self, srt_path: str, duration: float) -> list:
        """
        Loads subtitles as short pieces that can be shown one after another.

        Args:
            srt_path (str): Path to SRT file
            duration (float): Duration of the video, later subtitles are cut off

        Returns:
            subtitles (list): Entries of the form ((start, end), text)
        """
        equalize_subtitles(srt_path, SUBTITLE_MAX_CHARS)

        subtitles = []
        for times, text in file_to_subtitles(srt_path, encoding="utf-8"):
            text = " ".join(text.split())
            if not times or not text:
                continue

            # Many display fonts only have the plain variants
            text = text.translate(str.maketrans("‘’“”–—\u00a0", "''\"\"-- ")).replace("…", "...")

            pieces = [text]
            if CJK_PATTERN.search(text):
                # Chinese and Japanese have no spaces to split at
                size = math.ceil(len(text) / math.ceil(len(text) / SUBTITLE_MAX_CHARS))
                pieces = [text[i : i + size].strip() for i in range(0, len(text), size)]

            start, end = times
            piece_duration = (end - start) / len(pieces)
            for index, piece in enumerate(pieces):
                piece_start = start + index * piece_duration
                piece_end = min(piece_start + piece_duration, duration)
                if piece and piece_start < piece_end:
                    subtitles.append(((piece_start, piece_end), piece))

        if not subtitles:
            raise RuntimeError("the subtitles are empty")

        return subtitles

    def _find_subtitle_font(self, text: str) -> str:
        """
        Finds a font that has all characters of a text. The configured font is preferred,
        but display fonts often have no accents or other scripts, and the characters would
        be missing in the video.

        Args:
            text (str): The text to show

        Returns:
            font (str): A font that Pillow can load
        """
        configured = os.path.join(get_fonts_dir(), get_font())
        characters = {character for character in text if not character.isspace()}

        candidates = []
        for font in [configured, *SUBTITLE_FALLBACK_FONTS]:
            try:
                loaded = ImageFont.truetype(font, 40)
            except OSError:
                if font == configured:
                    warning(f"Could not load the font {configured}. Trying another one.")
                continue

            def draw(character: str) -> tuple:
                mask = loaded.getmask(character)
                return mask.size, bytes(mask)

            # U+FFFF is never a character, so it shows what the font draws instead
            placeholder = draw("\uffff")
            missing = {character for character in characters if draw(character) == placeholder}
            if not missing:
                return font
            candidates.append((len(missing), len(candidates), font, missing))

        if not candidates:
            raise RuntimeError("no usable font found, check 'font' in config.json")

        _, _, font, missing = min(candidates)
        warning(
            f"No font has all characters of the subtitles, missing: {''.join(sorted(missing))}. "
            "Put a font for your language into the fonts folder and set 'font' in config.json."
        )
        return font

    def _create_subtitles_clip(self, srt_path: str, duration: float) -> SubtitlesClip:
        """
        Creates the clip that shows the subtitles in the center of the video.

        Args:
            srt_path (str): Path to SRT file
            duration (float): Duration of the video

        Returns:
            clip (SubtitlesClip): The clip
        """
        subtitles = self._load_subtitles(srt_path, duration)
        font = self._find_subtitle_font("".join(text for _, text in subtitles))
        loaded = ImageFont.truetype(font, SUBTITLE_FONT_SIZE)

        def make_textclip(text: str) -> TextClip:
            # Long words are made smaller, they would not fit on the screen
            width = max(loaded.getlength(text), 1)
            font_size = int(SUBTITLE_FONT_SIZE * min(1, SUBTITLE_MAX_WIDTH / width))
            return TextClip(
                font=font,
                text=text,
                font_size=max(font_size, 1),
                color="#FFFF00",
                stroke_color="black",
                stroke_width=SUBTITLE_STROKE_WIDTH,
                # Room for the stroke and for letters that go below the line
                margin=(12, 24),
                method="label",
            )

        clip = SubtitlesClip(subtitles, make_textclip=make_textclip)
        return clip.with_position(("center", "center"))

    def _create_image_clip(self, image_path: str) -> ImageClip | None:
        """
        Creates a clip that shows an image on the whole screen. The image is cropped to the
        format of the video.

        Args:
            image_path (str): Path to the image

        Returns:
            clip (ImageClip | None): The clip, None if the image cannot be read
        """
        if get_verbose():
            info(f" => Resizing Image: {image_path} to {VIDEO_SIZE[0]}x{VIDEO_SIZE[1]}")

        try:
            with Image.open(image_path) as image:
                fitted = ImageOps.fit(image.convert("RGB"), VIDEO_SIZE, Image.Resampling.LANCZOS)
        except OSError as e:
            warning(f"Skipping unreadable image {image_path}: {e}")
            return None

        return ImageClip(np.asarray(fitted))

    def combine(self) -> str:
        """
        Combines everything into the final video.

        Returns:
            path (str): The path to the generated MP4 File.
        """
        print(colored("[+] Combining images...", "blue"))

        image_clips = [self._create_image_clip(image_path) for image_path in self.images]
        image_clips = [clip for clip in image_clips if clip is not None]
        if not image_clips:
            raise VideoGenerationError("There are no images to create a video from.")

        combined_image_path = self._temp_path("mp4")
        audio_files = []

        try:
            tts_clip = AudioFileClip(self.tts_path)
            audio_files.append(tts_clip)
            max_duration = tts_clip.duration
            req_dur = max_duration / len(image_clips)

            final_clip = concatenate_videoclips(
                [clip.with_duration(req_dur) for clip in image_clips]
            )

            try:
                subtitles_path = self.generate_subtitles(self.tts_path)
                subtitles = self._create_subtitles_clip(subtitles_path, max_duration)
                final_clip = CompositeVideoClip([final_clip, subtitles])
            except Exception as e:
                warning(f"Failed to generate subtitles, continuing without subtitles: {e}")

            audio = [tts_clip]
            random_song = choose_random_song()
            if random_song:
                try:
                    song_clip = AudioFileClip(random_song)
                    audio_files.append(song_clip)
                    # Turn down volume
                    audio.append(
                        song_clip.subclipped(
                            0, min(song_clip.duration, max_duration)
                        ).with_effects([afx.MultiplyVolume(MUSIC_VOLUME)])
                    )
                except Exception as e:
                    warning(f"Could not use the song {random_song}, continuing without music: {e}")

            final_clip = final_clip.with_audio(
                CompositeAudioClip(audio).with_duration(max_duration)
            ).with_duration(max_duration)

            # Apple devices do not play MP3 audio in an MP4 file
            final_clip.write_videofile(
                combined_image_path,
                fps=VIDEO_FPS,
                codec="libx264",
                audio_codec="aac",
                audio_fps=44100,
                temp_audiofile_path=os.path.dirname(combined_image_path),
                threads=get_threads(),
                ffmpeg_params=["-movflags", "+faststart"],
            )
        finally:
            # Windows cannot delete files that are still open
            for audio_file in audio_files:
                audio_file.close()

        success(f'Wrote Video to "{combined_image_path}"')

        return combined_image_path

    def set_topic(self, topic: str) -> str:
        """
        Sets a user-provided topic for the next video instead of generating one.

        Args:
            topic (str): The topic / video idea supplied by the user.

        Returns:
            topic (str): The cleaned topic that was stored.

        Raises:
            ValueError: If the topic is empty or whitespace only.
        """
        cleaned = " ".join(str(topic).split())

        if not cleaned:
            raise ValueError("Topic cannot be empty.")

        self.subject = cleaned

        return cleaned

    def generate_video(self, tts_instance: TTS, topic: str | None = None) -> str:
        """
        Generates a YouTube Short based on the provided niche and language.

        Args:
            tts_instance (TTS): Instance of TTS Class.
            topic (str | None): Optional user-provided topic. When given, the
                LLM topic generation step is skipped and this topic is used
                as the subject of the video instead.

        Returns:
            path (str): The path to the generated MP4 File.

        Raises:
            VideoGenerationError: If the video could not be generated
        """
        self._reset()

        # Checked first, the steps before the images take minutes
        if not get_nanobanana2_api_key():
            raise VideoGenerationError(
                "nanobanana2_api_key is not configured, images cannot be generated. Set it in "
                "config.json, or set the environment variable GEMINI_API_KEY."
            )

        steps: list[tuple[str, Callable]] = [
            ("Generating the script", self.generate_script),
            ("Generating the title and description", self.generate_metadata),
            ("Generating the image prompts", self.generate_prompts),
            ("Generating the images", self.generate_images),
            (
                "Generating the voiceover",
                lambda: self.generate_script_to_speech(tts_instance),
            ),
            ("Combining everything", self.combine),
        ]

        # Use the custom topic if one was supplied, otherwise generate one
        if topic is not None and topic.strip():
            self.set_topic(topic)

            if get_verbose():
                info(f" => Using custom topic: {self.subject}")
        else:
            steps.insert(0, ("Generating a topic", self.generate_topic))

        path = ""
        for index, (label, step) in enumerate(steps, start=1):
            # A local LLM can take minutes per step without any other output
            info(f" => [{index}/{len(steps)}] {label}...")
            try:
                path = step()
            except VideoGenerationError:
                raise
            except Exception as e:
                raise VideoGenerationError(f"{label} failed: {e}") from e

        if get_verbose():
            info(f" => Generated Video: {path}")

        self.video_path = os.path.abspath(path)

        return path

    def _wait_until(
        self,
        condition: Callable,
        message: str,
        timeout: float | None = None,
        poll_frequency: float = 0.25,
    ):
        """
        Waits until a condition is met in the browser.

        Args:
            condition (Callable): Gets the browser, returns something truthy when it is met
            message (str): What went wrong if that does not happen
            timeout (float | None): Seconds to wait, None uses STUDIO_TIMEOUT
            poll_frequency (float): Seconds between two checks

        Returns:
            result (Any): What the condition returned
        """
        driver = self.browser
        # Studio renders its page again all the time
        wait = WebDriverWait(
            driver,
            STUDIO_TIMEOUT if timeout is None else timeout,
            poll_frequency=poll_frequency,
            ignored_exceptions=[StaleElementReferenceException],
        )
        try:
            return wait.until(condition)
        except TimeoutException as e:
            details = [
                element.text.strip()
                for element in driver.find_elements(
                    By.CSS_SELECTOR, YOUTUBE_UPLOAD_ERROR_SELECTOR
                )
                if element.is_displayed() and element.text.strip()
            ]
            if details:
                message += f' YouTube says: "{details[0]}"'
            raise UploadError(f"{message} (page: {driver.current_url})") from e

    def _find_displayed(self, by: str, selector: str) -> WebElement | None:
        """
        Finds the first visible element.

        Args:
            by (str): The locator strategy
            selector (str): The selector

        Returns:
            element (WebElement | None): The element, None if there is none
        """
        for element in self.browser.find_elements(by, selector):
            if element.is_displayed():
                return element

        return None

    def _try_click(self, by: str, selector: str) -> bool:
        """
        Clicks an element if that is possible right now.

        Args:
            by (str): The locator strategy
            selector (str): The selector

        Returns:
            is_clicked (bool): Whether the element was clicked
        """
        element = self._find_displayed(by, selector)
        if element is None or element.get_attribute("aria-disabled") == "true":
            return False

        self.browser.execute_script("arguments[0].scrollIntoView({block: 'center'})", element)
        try:
            element.click()
            return True
        except (ElementClickInterceptedException, ElementNotInteractableException):
            return False

    def _click(self, by: str, selector: str, name: str) -> None:
        """
        Clicks an element as soon as that is possible.

        Args:
            by (str): The locator strategy
            selector (str): The selector
            name (str): What the user calls the element, for the error message

        Returns:
            None
        """
        self._wait_until(
            lambda _: self._try_click(by, selector),
            f"Could not click {name} in YouTube Studio.",
        )

    def _select_radio(self, name: str, label: str) -> None:
        """
        Selects a radio button of YouTube Studio by its name.

        Args:
            name (str): The name attribute, it does not depend on language or order
            label (str): What the user calls the option, for the error message

        Returns:
            None
        """
        self._click(By.NAME, name, label)

        def is_selected(driver: webdriver.Firefox) -> bool:
            element = self._find_displayed(By.NAME, name)
            return element is not None and element.get_attribute("aria-checked") != "false"

        self._wait_until(is_selected, f"YouTube Studio did not select {label}.", timeout=10)

    def _fill_textbox(self, element: WebElement, text: str, name: str) -> None:
        """
        Replaces the content of a textbox of YouTube Studio. Does nothing if the textbox
        already has the content.

        Args:
            element (WebElement): The contenteditable element
            text (str): The new content
            name (str): What the user calls the textbox, for the error message

        Returns:
            None
        """
        # Tab leaves the textbox, and Selenium reads U+E000 to U+F8FF as special keys
        text = re.sub(r"[^\S\n]", " ", text.replace("\r\n", "\n"))
        text = re.sub(r"[\x00-\x09\x0b-\x1f\x7f\ue000-\uf8ff]", "", text)
        typed = _close_hashtags(text)
        select_all = (Keys.COMMAND if sys.platform == "darwin" else Keys.CONTROL) + "a"

        def content() -> str:
            return "".join(str(element.get_property("innerText") or "").split())

        expected = "".join(text.split())
        if content() == expected:
            return

        for _ in range(3):
            try:
                element.click()
            except ElementClickInterceptedException:
                # Typing focuses the element as well
                pass

            # Element.clear() sets innerHTML, which the Content Security Policy of
            # YouTube Studio forbids
            element.send_keys(select_all)
            element.send_keys(Keys.DELETE)
            element.send_keys(typed)

            try:
                self._wait_until(lambda _: content() == expected, "", timeout=3)
                break
            except UploadError:
                continue
        else:
            if not content():
                raise UploadError(f"Could not enter the {name} in YouTube Studio.")
            warning(f"YouTube Studio changed the {name} to: {element.text}")

        # Not fatal, the next click waits as well
        try:
            self._wait_until(
                lambda _: self._find_displayed(By.CSS_SELECTOR, YOUTUBE_SUGGESTION_SELECTOR)
                is None,
                "",
                timeout=5,
            )
        except UploadError:
            pass

    def _find_textboxes(self, driver: webdriver.Firefox) -> tuple[WebElement, WebElement] | None:
        """
        Finds the textboxes of the upload dialog.

        Args:
            driver (webdriver.Firefox): The browser

        Returns:
            textboxes (tuple[WebElement, WebElement] | None): Title and description, None
                if the dialog does not show them yet
        """
        title = self._find_displayed(By.CSS_SELECTOR, YOUTUBE_TITLE_SELECTOR)
        description = self._find_displayed(By.CSS_SELECTOR, YOUTUBE_DESCRIPTION_SELECTOR)
        if title and description:
            return title, description

        textboxes = [
            element
            for element in driver.find_elements(By.ID, YOUTUBE_TEXTBOX_ID)
            if element.is_displayed()
        ]
        return (textboxes[0], textboxes[-1]) if len(textboxes) >= 2 else None

    def _is_uploading(self, driver: webdriver.Firefox) -> bool:
        """
        Checks if YouTube Studio is still receiving the video file. Closing the browser
        before that is done loses the video.

        Args:
            driver (webdriver.Firefox): The browser

        Returns:
            is_uploading (bool): True while the file is uploaded
        """
        for element in driver.find_elements(By.CSS_SELECTOR, YOUTUBE_UPLOAD_PROGRESS_SELECTOR):
            if element.get_attribute("uploading") is not None:
                return True
            if re.match(r"\s*upload(ing)?\b.*\d\s*%", element.text, re.IGNORECASE | re.DOTALL):
                return True

        return False

    def _find_video_id(self, driver: webdriver.Firefox) -> str | None:
        """
        Finds the ID of the new video in the upload dialog.

        Args:
            driver (webdriver.Firefox): The browser

        Returns:
            video_id (str | None): The ID, None if it is not shown (yet)
        """
        for link in driver.find_elements(By.CSS_SELECTOR, YOUTUBE_VIDEO_LINK_SELECTOR):
            match = re.search(
                r"(?:youtu\.be/|/shorts/|[?&]v=|/video/)([\w-]{11})(?![\w-])",
                link.get_attribute("href") or "",
            )
            if match:
                return match.group(1)

        return None

    def _find_video_id_in_list(self) -> str | None:
        """
        Finds the ID of the new video in the list of all Shorts of the channel.

        Returns:
            video_id (str | None): The ID, None if the video is not in the list
        """
        self.browser.get(f"{YOUTUBE_STUDIO_URL}/channel/{self.channel_id}/videos/short")
        title = "".join(self.metadata["title"].split())

        def find(driver: webdriver.Firefox) -> str | None:
            for row in driver.find_elements(By.CSS_SELECTOR, YOUTUBE_VIDEO_ROW_SELECTOR):
                # The first row can be an older video while YouTube updates the list
                if title not in "".join(row.text.split()):
                    continue
                for link in row.find_elements(By.TAG_NAME, "a"):
                    match = re.search(r"/video/([\w-]{11})/", link.get_attribute("href") or "")
                    if match:
                        return match.group(1)
            return None

        try:
            return self._wait_until(find, "", timeout=min(STUDIO_TIMEOUT, 30))
        except UploadError:
            return None

    def get_channel_id(self) -> str:
        """
        Gets the Channel ID of the YouTube Account.

        Returns:
            channel_id (str): The Channel ID.
        """
        if self._configured_channel_id:
            return self._configured_channel_id

        self.browser.get(YOUTUBE_STUDIO_URL)
        match = self._wait_until(
            lambda driver: re.search(r"/channel/([\w-]+)", driver.current_url),
            "YouTube Studio did not open. Check that the Firefox profile is logged in to "
            "YouTube and that the account has a channel.",
        )
        self.channel_id = match.group(1)

        return self.channel_id

    def _open_upload_dialog(self) -> None:
        """
        Opens the upload dialog of the channel and selects the video file.

        Returns:
            None
        """
        channel_id = self.get_channel_id()
        driver = self.browser
        driver.get(f"{YOUTUBE_STUDIO_URL}/channel/{channel_id}/videos/upload?d=ud")

        file_inputs = self._wait_until(
            lambda _: driver.find_elements(By.CSS_SELECTOR, YOUTUBE_FILE_INPUT_SELECTOR),
            f"YouTube Studio did not open the upload dialog for the channel {channel_id}. Check "
            "that the Firefox profile is logged in and has access to this channel.",
        )

        # Never publish on another channel than the requested one
        opened = re.search(r"/channel/([\w-]+)", driver.current_url)
        if opened and opened.group(1) != channel_id:
            raise UploadError(
                f"YouTube Studio opened the channel {opened.group(1)} instead of {channel_id}. "
                "Switch to the right channel in this Firefox profile and try again."
            )

        file_inputs[0].send_keys(self.video_path)

    def _go_to_visibility(self) -> None:
        """
        Clicks through the steps of the upload dialog until the visibility can be selected.

        Returns:
            None
        """

        def is_visibility_shown(driver: webdriver.Firefox) -> bool:
            if self._find_displayed(By.NAME, YOUTUBE_VISIBILITY_NAME) is not None:
                return True

            # Usually takes three clicks, but some channels have additional steps
            self._try_click(By.ID, YOUTUBE_NEXT_BUTTON_ID)
            return False

        self._wait_until(
            is_visibility_shown,
            "YouTube Studio did not show the visibility options.",
            poll_frequency=1,
        )

    def _finish_upload(self) -> None:
        """
        Saves the video and waits until YouTube Studio confirms it.

        Returns:
            None
        """
        self._click(By.ID, YOUTUBE_DONE_BUTTON_ID, "Done")

        def is_saved(driver: webdriver.Firefox) -> bool:
            # Shown if the copyright checks are not finished yet
            if self._try_click(By.CSS_SELECTOR, YOUTUBE_PUBLISH_ANYWAY_SELECTOR):
                return False

            return self._find_displayed(By.ID, YOUTUBE_DONE_BUTTON_ID) is None

        self._wait_until(is_saved, "YouTube Studio did not confirm that the video was saved.")

    def upload_video(self) -> bool:
        """
        Uploads the video to YouTube. The browser is closed afterwards.

        Returns:
            success (bool): Whether the upload was successful or not.
        """
        self.uploaded_video_url = None

        try:
            if not self.video_path or not os.path.isfile(self.video_path):
                raise UploadError(f"There is no video to upload: {self.video_path}")
            if not self.metadata.get("title"):
                raise UploadError("The video has no title.")

            verbose = get_verbose()

            if verbose:
                info("\t=> Opening YouTube Studio...")
            self._open_upload_dialog()

            title_el, description_el = self._wait_until(
                self._find_textboxes, "YouTube Studio did not accept the video file."
            )

            if verbose:
                info("\t=> Setting title...")
            title = " ".join(self.metadata["title"].split())
            try:
                # Studio fills in the file name, which must not happen after typing the title
                self._wait_until(lambda _: title_el.text.strip(), "", timeout=5)
            except UploadError:
                pass
            self._fill_textbox(title_el, title, "title")

            if verbose:
                info("\t=> Setting description...")
            self._fill_textbox(
                description_el, self.metadata.get("description") or "", "description"
            )
            # The file name can still arrive late
            self._fill_textbox(title_el, title, "title")

            if verbose:
                info("\t=> Setting `made for kids` option...")
            if get_is_for_kids():
                self._select_radio(YOUTUBE_MADE_FOR_KIDS_NAME, "'made for kids'")
            else:
                self._select_radio(YOUTUBE_NOT_MADE_FOR_KIDS_NAME, "'not made for kids'")

            if verbose:
                info("\t=> Clicking next...")
            self._go_to_visibility()

            if verbose:
                info("\t=> Setting as unlisted...")
            self._select_radio(YOUTUBE_VISIBILITY_NAME, "'unlisted'")

            if verbose:
                info("\t=> Waiting for the upload to finish...")
            self._wait_until(
                lambda driver: not self._is_uploading(driver),
                "The upload did not finish in time.",
                timeout=UPLOAD_TIMEOUT,
            )
            video_id = self._find_video_id(self.browser)

            if verbose:
                info("\t=> Clicking done button...")
            self._finish_upload()
        except Exception as e:
            message = e.msg if isinstance(e, WebDriverException) else e
            error(f"Failed to upload the video: {type(e).__name__}: {message}")
            self.quit()
            return False
        except BaseException:
            # Ctrl+C
            self.quit()
            raise

        # The video is online now. Whatever fails from here on must not look like a failed
        # upload, or the video gets uploaded a second time.
        try:
            if verbose:
                info("\t=> Getting video URL...")
            video_id = video_id or self._find_video_id_in_list()
        except Exception as e:
            warning(f"Could not look up the URL of the video: {e}")
        finally:
            self.quit()

        if video_id:
            self.uploaded_video_url = build_url(video_id)
            success(f" => Uploaded Video: {self.uploaded_video_url}")
        else:
            warning("Uploaded the video, but YouTube Studio did not show its URL.")

        try:
            # Add video to cache
            self.add_video(
                {
                    "title": self.metadata["title"],
                    "description": self.metadata.get("description", ""),
                    "url": self.uploaded_video_url or "",
                    "date": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                }
            )
        except Exception as e:
            warning(f"Could not save the video in the list of uploaded videos: {e}")

        return True

    def get_videos(self) -> List[dict]:
        """
        Gets the uploaded videos from the YouTube Channel.

        Returns:
            videos (List[dict]): The uploaded videos.
        """
        account = get_account("youtube", self._account_uuid) or {}

        return account.get("videos", [])
