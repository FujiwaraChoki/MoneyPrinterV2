"""KIE.ai image generation client.

KIE.ai exposes image models (including Google's nano-banana family) through an
asynchronous task API: POST /api/v1/jobs/createTask returns a taskId, then
GET /api/v1/jobs/recordInfo is polled until the task reaches a terminal state.
"""
import time

import requests

from config import (
    get_kie_api_key,
    get_kie_image_model,
    get_kie_image_resolution,
)

KIE_BASE_URL = "https://api.kie.ai"
CREATE_TASK_URL = f"{KIE_BASE_URL}/api/v1/jobs/createTask"
RECORD_INFO_URL = f"{KIE_BASE_URL}/api/v1/jobs/recordInfo"
REQUEST_TIMEOUT = 60
POLL_INTERVAL_SECONDS = 3
POLL_TIMEOUT_SECONDS = 300


class KieError(RuntimeError):
    """Raised when a KIE.ai image generation request fails."""


def _headers() -> dict:
    """
    Builds the bearer-auth headers.

    Returns:
        headers (dict): Request headers

    Raises:
        KieError: If no API key is configured
    """
    api_key = get_kie_api_key()

    if not api_key:
        raise KieError(
            "No KIE.ai API key configured. Set KIE_API_KEY in the environment or "
            "kie_api_key in config.json."
        )

    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }


def _read_body(response: requests.Response) -> dict:
    """
    Parses a KIE.ai envelope, which returns {code, msg, data} even on HTTP 200.

    Args:
        response (requests.Response): HTTP response

    Returns:
        data (dict): The envelope's data payload

    Raises:
        KieError: On a non-JSON body or a non-200 business code
    """
    try:
        body = response.json()
    except ValueError as exc:
        raise KieError(
            f"KIE.ai returned a non-JSON response (HTTP {response.status_code})"
        ) from exc

    if body.get("code") != 200:
        raise KieError(f"KIE.ai error {body.get('code')}: {body.get('msg')}")

    return body.get("data") or {}


def create_task(prompt: str, aspect_ratio: str, model: str, resolution: str) -> str:
    """
    Submits a text-to-image task.

    Args:
        prompt (str): Image prompt
        aspect_ratio (str): Aspect ratio such as "9:16"
        model (str): KIE model identifier
        resolution (str): "1K", "2K" or "4K"

    Returns:
        task_id (str): The task identifier to poll

    Raises:
        KieError: If the task could not be created
    """
    payload = {
        "model": model,
        "input": {
            "prompt": prompt,
            "aspect_ratio": aspect_ratio,
            "resolution": resolution,
            "output_format": "png",
        },
    }

    try:
        response = requests.post(
            CREATE_TASK_URL,
            json=payload,
            headers=_headers(),
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        raise KieError(f"Could not reach KIE.ai to create the image task: {exc}") from exc

    task_id = _read_body(response).get("taskId")

    if not task_id:
        raise KieError("KIE.ai did not return a taskId")

    return task_id


def wait_for_result(task_id: str, timeout: int = POLL_TIMEOUT_SECONDS) -> str:
    """
    Polls a task until it reaches a terminal state.

    Args:
        task_id (str): Task identifier from create_task
        timeout (int): Maximum seconds to wait

    Returns:
        url (str): URL of the generated image

    Raises:
        KieError: On failure, rejection or timeout
    """
    deadline = time.time() + timeout

    while time.time() < deadline:
        time.sleep(POLL_INTERVAL_SECONDS)

        try:
            response = requests.get(
                RECORD_INFO_URL,
                params={"taskId": task_id},
                headers=_headers(),
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
        except requests.RequestException as exc:
            raise KieError(f"Could not poll KIE.ai task {task_id}: {exc}") from exc

        data = _read_body(response)
        state = data.get("state")

        if state == "success":
            urls = (data.get("response") or {}).get("resultUrls") or []

            if not urls:
                raise KieError(f"KIE.ai task {task_id} succeeded without a result URL")

            return urls[0]

        if state == "fail":
            raise KieError(
                f"KIE.ai task {task_id} failed: {data.get('failCode')} {data.get('failMsg')}"
            )

    raise KieError(f"KIE.ai task {task_id} did not finish within {timeout} seconds")


def download_image(url: str) -> bytes:
    """
    Downloads a generated image.

    Args:
        url (str): Image URL from wait_for_result

    Returns:
        content (bytes): Raw image bytes

    Raises:
        KieError: If the download fails
    """
    try:
        response = requests.get(url, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
    except requests.RequestException as exc:
        raise KieError(f"Could not download the generated image: {exc}") from exc

    return response.content


def generate_image(
    prompt: str,
    aspect_ratio: str = "9:16",
    model: str = None,
    resolution: str = None,
) -> bytes:
    """
    Generates one image and returns its bytes.

    Args:
        prompt (str): Image prompt
        aspect_ratio (str): Aspect ratio, defaults to a vertical Short
        model (str): Optional model override
        resolution (str): Optional resolution override

    Returns:
        content (bytes): Raw image bytes
    """
    return download_image(
        wait_for_result(
            create_task(
                prompt,
                aspect_ratio,
                model or get_kie_image_model(),
                resolution or get_kie_image_resolution(),
            )
        )
    )
