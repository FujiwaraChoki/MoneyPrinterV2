"""HTTP requests to text, image and speech APIs, with retries and readable errors."""

import re
import time

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import requests

from urllib3.exceptions import NewConnectionError

from status import warning

CONNECT_TIMEOUT = 15
MAX_DELAY = 60.0
RETRY_STATUS_CODES = {408, 429, 500, 502, 503, 504, 529}
# Another request would fail for the same reason. A 400 is about a single prompt.
PERMANENT_STATUS_CODES = {401, 402, 403, 404, 405}
# Errors that only the user can solve, whatever the status code says
PERMANENT_ERRORS = (
    "insufficient_quota",
    "billing_hard_limit_reached",
    "API_KEY_INVALID",
    "subscription_sharing_usage_limit_exceeded",
)
MAX_MESSAGE_LENGTH = 300


class ApiError(RuntimeError):
    """
    Raised when an API request failed.
    """

    def __init__(
        self, message: str, is_permanent: bool = False, status: int = 0, code: str = ""
    ) -> None:
        """
        Constructor.

        Args:
            message (str): The message, without any secrets
            is_permanent (bool): Whether other requests would fail as well
            status (int): The HTTP status code, 0 if there was no response
            code (str): The error code of the API, if it sent one

        Returns:
            None
        """
        super().__init__(message)
        self.is_permanent = is_permanent
        self.status = status
        self.code = code


def _get_requested_delay(response: requests.Response) -> float:
    """
    Gets how long an API asks to wait before the next request.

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


def _get_error(response: requests.Response) -> tuple[str, str]:
    """
    Gets the message and the code from an error response.

    Args:
        response (requests.Response): The error response

    Returns:
        error (tuple[str, str]): The message with the status code, and the code of the API
    """
    message, code = "", ""
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        error = body.get("error") or body.get("message") or body.get("detail") or ""
        if isinstance(error, dict):
            message = str(error.get("message") or "")
            code = str(error.get("code") or error.get("type") or "")
        else:
            message = str(error)

    if not message:
        message = response.text or response.reason or ""
    return f"HTTP {response.status_code} {' '.join(message.split())}".strip(), code


def _is_refused(err: requests.RequestException) -> bool:
    """
    Checks if nothing answered at the address, in contrast to a connection that broke.

    Args:
        err (requests.RequestException): The error

    Returns:
        refused (bool): True if no connection was established
    """
    cause = err.args[0] if err.args else None
    return isinstance(getattr(cause, "reason", None), NewConnectionError)


def _shorten(text: str, api_key: str) -> str:
    """
    Prepares a text from a server for an error message.

    Args:
        text (str): The text
        api_key (str): The API key, which some servers repeat

    Returns:
        text (str): The text without the key, not longer than MAX_MESSAGE_LENGTH
    """
    if api_key:
        text = text.replace(api_key, "***")
        # OpenAI repeats its beginning and end: "sk-proj-********abcd"
        text = re.sub(rf"{re.escape(api_key[:4])}\S*\*\S*", "***", text)
    # http://user:password@host
    text = re.sub(r"(https?://)[^/@\s]*@", r"\1", text)
    return text[:MAX_MESSAGE_LENGTH]


def send_request(
    method: str,
    url: str,
    label: str,
    api_key: str = "",
    headers: dict | None = None,
    payload: dict | None = None,
    params: dict | None = None,
    timeout: float = 180,
    max_attempts: int = 4,
    base_delay: float = 2.0,
) -> requests.Response:
    """
    Sends a request to an API. Rate limits, server errors and connection problems are
    retried with an increasing delay, everything else fails at once.

    Args:
        method (str): "GET" or "POST"
        url (str): The URL
        label (str): The name of the API for messages
        api_key (str): The API key. Sent as a bearer token, unless headers contain it.
        headers (dict | None): Additional headers
        payload (dict | None): The JSON body
        params (dict | None): The query parameters
        timeout (float): Seconds to wait for data
        max_attempts (int): How often to try
        base_delay (float): Seconds before the second attempt, doubled for every other

    Returns:
        response (requests.Response): The successful response

    Raises:
        ApiError: If there is no successful response
    """
    if not re.fullmatch(r"[\x21-\x7e]*", api_key):
        raise ApiError(
            f"{label}: the API key contains spaces or special characters. Copy it again.",
            is_permanent=True,
        )
    if not re.match(r"https?://[^/]", url):
        raise ApiError(
            f"{label}: '{_shorten(url, api_key)}' is not a valid URL, "
            "it must start with http:// or https://",
            is_permanent=True,
        )

    headers = dict(headers or {})
    if api_key and api_key not in headers.values():
        headers["Authorization"] = f"Bearer {api_key}"

    for attempt in range(1, max_attempts + 1):
        delay = min(base_delay * 2 ** (attempt - 1), MAX_DELAY)
        status, code, is_rate_limited = 0, "", False

        try:
            response = requests.request(
                method,
                url,
                headers=headers,
                json=payload,
                params=params,
                timeout=(CONNECT_TIMEOUT, timeout),
                # Would turn a POST into a GET, or send the key to another server
                allow_redirects=method == "GET" and not api_key,
                # Without it, requests replaces the key with a login from ~/.netrc
                auth=(lambda request: request) if api_key else None,
            )
        except (
            requests.ConnectionError,
            requests.Timeout,
            requests.exceptions.ChunkedEncodingError,
        ) as e:
            if _is_refused(e) and urlsplit(url).hostname in ("127.0.0.1", "localhost", "::1"):
                raise ApiError(
                    f"{label}: nothing is running at {_shorten(url, api_key)}. "
                    "Start the server or correct its URL in config.json.",
                    is_permanent=True,
                ) from None
            reason = f"no response ({type(e).__name__})"
        except (requests.RequestException, ValueError) as e:
            # The message of the exception can contain the headers
            raise ApiError(
                f"{label}: the request could not be sent ({type(e).__name__})",
                is_permanent=True,
            ) from None
        else:
            status = response.status_code
            if 200 <= status < 300:
                return response
            if response.is_redirect:
                target = response.headers["Location"].split("?")[0]
                raise ApiError(
                    f"{label} moved to {_shorten(target, api_key)}. "
                    "Correct the URL in config.json.",
                    is_permanent=True,
                    status=status,
                )

            reason, code = _get_error(response)
            reason = _shorten(reason, api_key)
            is_rate_limited = status == 429
            is_permanent = any(
                name == code or f'"{name}"' in response.text for name in PERMANENT_ERRORS
            )

            if is_permanent or status not in RETRY_STATUS_CODES:
                raise ApiError(
                    f"{label}: {reason}",
                    is_permanent=is_permanent or status in PERMANENT_STATUS_CODES,
                    status=status,
                    code=code,
                )

            requested_delay = _get_requested_delay(response)
            if requested_delay > MAX_DELAY:
                raise ApiError(
                    f"{label}: {reason} (try again in {requested_delay:.0f} seconds)",
                    is_permanent=True,
                    status=status,
                    code=code,
                )
            delay = max(delay, requested_delay)

        if attempt < max_attempts:
            warning(
                f"{label}: {reason}. Retrying in {delay:.0f} seconds "
                f"({attempt}/{max_attempts})..."
            )
            time.sleep(delay)

    raise ApiError(
        f"{label}: {reason} (gave up after {max_attempts} attempts)",
        is_permanent=is_rate_limited,
        status=status,
        code=code,
    )


def get_json(response: requests.Response, label: str) -> dict:
    """
    Gets the JSON object from a response.

    Args:
        response (requests.Response): The response
        label (str): The name of the API for messages

    Returns:
        body (dict): The parsed body

    Raises:
        ApiError: If the body is something else
    """
    try:
        body = response.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise ApiError(f"{label} returned an invalid response. Check its URL in config.json.")
    return body
