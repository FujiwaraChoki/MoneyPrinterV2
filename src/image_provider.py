"""Images for a prompt, from an image model or a stock photo service."""

import base64
import os
import re
import threading

from collections import deque
from io import BytesIO
from urllib.parse import urljoin

from PIL import Image, ImageOps, PngImagePlugin

from api_client import ApiError, get_json, send_request
from config import (
    OPENAI_BASE_URL,
    get_image_provider,
    get_nanobanana2_api_base_url,
    get_nanobanana2_api_key,
    get_nanobanana2_aspect_ratio,
    get_nanobanana2_model,
    get_openai_image_api_key,
    get_openai_image_base_url,
    get_openai_image_model,
    get_openai_image_size,
    get_pexels_api_key,
)

PROVIDER_LABELS = {
    "gemini": "Gemini image API",
    "openai": "OpenAI-compatible image API",
    "pexels": "Pexels",
}

PEXELS_BASE_URL = "https://api.pexels.com/v1"
# Renders a photo in the size of a Short, instead of downloading 20 megapixels
PEXELS_CROP = "auto=compress&cs=tinysrgb&fit=crop&w=1080&h=1920"

IMAGE_MAX_ATTEMPTS = 5
IMAGE_RETRY_BASE_DELAY = 4.0
IMAGE_TIMEOUT = 300

MAX_SEARCH_WORDS = 4
# Words that describe the style of a generated image or have no meaning for a search
IGNORED_SEARCH_WORDS = frozenset(
    """
    a an and any are as at background be being beautiful behind below bright by camera
    captured cinematic close closeup color colorful colors colour composition concept
    dark deep depicting depicts detail detailed details digital dramatic each epic extreme
    field focus for foreground frame from front full generate gentle glowing hd high highly
    his her hyper hyperrealistic illustration image in inside into intricate is it its large
    lens lighting lit looking macro medium mood moody near of on one onto or over painting
    photo photograph photography photorealistic picture portrait professional quality
    realistic render rendered rendering resolution scene shallow sharp shot show showing
    shows small soft some stunning style stylized surreal surrounded that the their there
    these this to toward towards two ultra under up vertical very vibrant view vivid warm
    while wide with
    """.split()
)

# The stock photos that were used last, so that a video does not repeat them
_recent_photos: deque[int] = deque(maxlen=100)
_recent_photos_lock = threading.Lock()


class ImageError(RuntimeError):
    """
    Raised when there is no image for a prompt.
    """

    def __init__(self, message: str, is_permanent: bool = False) -> None:
        """
        Constructor.

        Args:
            message (str): The message
            is_permanent (bool): Whether other prompts would fail for the same reason

        Returns:
            None
        """
        super().__init__(message)
        self.is_permanent = is_permanent


def _decode(data: object, label: str) -> bytes:
    """
    Decodes an image from an API response.

    Args:
        data (object): The base64 text
        label (str): The name of the API for messages

    Returns:
        image (bytes): The image file
    """
    try:
        return base64.b64decode(data)
    except (ValueError, TypeError) as e:
        raise ImageError(f"{label} returned an unusable image: {e}") from e


def _download(url: str, label: str) -> bytes:
    """
    Downloads an image that an API returned a link to.

    Args:
        url (str): The link
        label (str): The name of the API for messages

    Returns:
        image (bytes): The image file
    """
    try:
        return send_request("GET", url, label, max_attempts=3).content
    except ApiError as e:
        # Even a 404 only concerns this image
        raise ImageError(f"Could not download the image. {e}") from e


def _write_image(image_bytes: bytes, output_path: str, label: str, credit: str) -> str:
    """
    Writes an image as a PNG file, whatever format it has.

    Args:
        image_bytes (bytes): The image file
        output_path (str): Where to write it
        label (str): The name of the API for messages
        credit (str): Whom to credit for the image, can be empty

    Returns:
        output_path (str): The written file
    """
    metadata = PngImagePlugin.PngInfo()
    if credit:
        metadata.add_itxt("Credit", credit)

    try:
        with Image.open(BytesIO(image_bytes)) as image:
            picture = ImageOps.exif_transpose(image).convert("RGB")
    except Exception as e:
        raise ImageError(f"{label} returned an unusable image: {e}") from e

    try:
        os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
        picture.save(output_path, "PNG", pnginfo=metadata)
    except OSError as e:
        raise ImageError(
            f"Could not write the image to {output_path}: {e}", is_permanent=True
        ) from e
    return output_path


def get_image_credit(image_path: str) -> str | None:
    """
    Gets whom to credit for an image. Pexels asks to mention the photographers.

    Args:
        image_path (str): An image written by generate_image

    Returns:
        credit (str | None): For example "Photo by Jane Doe on Pexels: https://...", or
            None if there is nobody to credit
    """
    try:
        with Image.open(image_path) as image:
            return str(image.info.get("Credit") or "") or None
    except OSError:
        return None


def _generate_with_gemini(prompt: str) -> tuple[bytes, str]:
    """
    Generates an image using the Gemini API (Nano Banana).

    Args:
        prompt (str): The description of the image

    Returns:
        image (tuple[bytes, str]): The image file, and no credit
    """
    label = PROVIDER_LABELS["gemini"]
    api_key = get_nanobanana2_api_key()
    response = send_request(
        "POST",
        f"{get_nanobanana2_api_base_url().rstrip('/')}"
        f"/models/{get_nanobanana2_model()}:generateContent",
        label,
        api_key,
        headers={"x-goog-api-key": api_key},
        payload={
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "responseModalities": ["IMAGE"],
                "imageConfig": {"aspectRatio": get_nanobanana2_aspect_ratio()},
            },
        },
        timeout=IMAGE_TIMEOUT,
        max_attempts=IMAGE_MAX_ATTEMPTS,
        base_delay=IMAGE_RETRY_BASE_DELAY,
    )
    body = get_json(response, label)

    reason = (body.get("promptFeedback") or {}).get("blockReason") or ""
    for candidate in body.get("candidates") or []:
        # Blocked candidates have no content
        content = candidate.get("content") or {}
        for part in content.get("parts") or []:
            inline_data = part.get("inlineData") or part.get("inline_data") or {}
            mime_type = inline_data.get("mimeType") or inline_data.get("mime_type") or ""
            if inline_data.get("data") and str(mime_type).startswith("image/"):
                return _decode(inline_data["data"], label), ""
        reason = reason or candidate.get("finishReason") or ""

    raise ImageError(
        f"{label} returned no image for this prompt{f' ({reason})' if reason else ''}"
    )


def _generate_with_openai(prompt: str) -> tuple[bytes, str]:
    """
    Generates an image using an OpenAI-compatible API.

    Args:
        prompt (str): The description of the image

    Returns:
        image (tuple[bytes, str]): The image file, and no credit
    """
    base_url = get_openai_image_base_url()
    label = PROVIDER_LABELS["openai"]
    response = send_request(
        "POST",
        f"{base_url}/images/generations",
        label,
        get_openai_image_api_key(),
        payload={
            "model": get_openai_image_model(),
            "prompt": prompt,
            "size": get_openai_image_size(),
            "n": 1,
        },
        timeout=IMAGE_TIMEOUT,
        max_attempts=IMAGE_MAX_ATTEMPTS,
        base_delay=IMAGE_RETRY_BASE_DELAY,
    )

    images = get_json(response, label).get("data")
    image = images[0] if isinstance(images, list) and images else None
    if isinstance(image, dict) and image.get("b64_json"):
        return _decode(image["b64_json"], label), ""
    if isinstance(image, dict) and image.get("url"):
        # Some servers only return a link, which can be relative
        url = urljoin(response.url, str(image["url"]))
        return _download(url, label), ""

    raise ImageError(f"{label} returned no image for this prompt")


def _get_search_words(prompt: str) -> list[str]:
    """
    Reduces an image prompt to the words that a photo search can work with.

    Args:
        prompt (str): The description of the image

    Returns:
        words (list[str]): The first meaningful words, at most MAX_SEARCH_WORDS
    """
    words = []
    for word in re.findall(r"[^\W\d_]+(?:['’][^\W\d_]+)?", prompt.lower()):
        # Single letters are left over from "8k" and the like, but can be words in Chinese
        if word in IGNORED_SEARCH_WORDS or (len(word) == 1 and word.isascii()):
            continue
        if word not in words:
            words.append(word)
    return words[:MAX_SEARCH_WORDS]


def _search_photos(words: list[str]) -> list[dict]:
    """
    Searches portrait photos on Pexels.

    Args:
        words (list[str]): The search words

    Returns:
        photos (list[dict]): The photos, the best match first
    """
    label = PROVIDER_LABELS["pexels"]
    api_key = get_pexels_api_key()
    response = send_request(
        "GET",
        f"{PEXELS_BASE_URL}/search",
        label,
        api_key,
        headers={"Authorization": api_key},
        params={"query": " ".join(words), "orientation": "portrait", "per_page": 30},
        timeout=30,
    )
    return [
        photo
        for photo in get_json(response, label).get("photos") or []
        if isinstance(photo, dict) and (photo.get("src") or {}).get("original")
    ]


def _choose_photo(photos: list[dict]) -> dict | None:
    """
    Chooses the best photo that was not used recently, and remembers it.

    Args:
        photos (list[dict]): The photos, the best match first

    Returns:
        photo (dict | None): The photo, or None if all of them were used
    """
    with _recent_photos_lock:
        for photo in photos:
            if photo.get("id") not in _recent_photos:
                _recent_photos.append(photo.get("id"))
                return photo
    return None


def _find_with_pexels(prompt: str) -> tuple[bytes, str]:
    """
    Finds a stock photo that matches a prompt.

    Args:
        prompt (str): The description of the image

    Returns:
        image (tuple[bytes, str]): The photo and whom to credit
    """
    words = _get_search_words(prompt)
    photo, used_photos = None, []
    # Fewer words find more
    for count in sorted({len(words), min(2, len(words)), min(1, len(words))}, reverse=True):
        if count:
            photos = _search_photos(words[:count])
            used_photos = used_photos or photos
            photo = _choose_photo(photos)
        if photo:
            break

    if not photo and not used_photos:
        raise ImageError(f"Pexels has no photo for '{' '.join(words) or prompt}'")
    # The same photo again is better than none
    photo = photo or used_photos[0]

    image_bytes = _download(f"{photo['src']['original']}?{PEXELS_CROP}", PROVIDER_LABELS["pexels"])
    photographer = photo.get("photographer") or "an unknown photographer"
    credit = f"Photo by {photographer} on Pexels: {photo.get('url') or 'https://www.pexels.com'}"
    return image_bytes, credit


def check_image_provider() -> str | None:
    """
    Checks the settings of the configured provider, without sending a request.

    Returns:
        problem (str | None): What to do before images can be generated, or None if
            everything is configured
    """
    provider = get_image_provider()

    if provider == "gemini" and not get_nanobanana2_api_key():
        return (
            "nanobanana2_api_key is not configured. Set it in config.json, or set the "
            "environment variable GEMINI_API_KEY."
        )
    if provider == "pexels" and not get_pexels_api_key():
        return (
            "pexels_api_key is not configured. Get a free key at "
            "https://www.pexels.com/api/ and set it in config.json, or set the "
            "environment variable PEXELS_API_KEY."
        )
    # Local servers do not need a key
    if (
        provider == "openai"
        and get_openai_image_base_url() == OPENAI_BASE_URL
        and not get_openai_image_api_key()
    ):
        return (
            "openai_image_api_key is not configured. Set it or openai_api_key in "
            "config.json, or set the environment variable OPENAI_API_KEY."
        )
    return None


def generate_image(prompt: str, output_path: str) -> str:
    """
    Gets an image for a prompt from the configured provider.

    Args:
        prompt (str): The description of the image
        output_path (str): Where to write the image, as a PNG file

    Returns:
        output_path (str): The written file

    Raises:
        ImageError: If there is no image. is_permanent tells if other prompts would fail
            for the same reason.
    """
    problem = check_image_provider()
    if problem:
        raise ImageError(problem, is_permanent=True)

    provider = get_image_provider()
    generate = {
        "gemini": _generate_with_gemini,
        "openai": _generate_with_openai,
        "pexels": _find_with_pexels,
    }[provider]

    try:
        image_bytes, credit = generate(prompt)
    except ApiError as e:
        raise ImageError(str(e), is_permanent=e.is_permanent) from e
    return _write_image(image_bytes, output_path, PROVIDER_LABELS[provider], credit)
