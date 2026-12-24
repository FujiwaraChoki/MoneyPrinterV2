"""
Keeps the finished videos in a bucket, for example at Cloudflare R2. Without one, they stay
on the disk of the server.

Requests are signed as described in
https://docs.aws.amazon.com/AmazonS3/latest/API/sig-v4-authenticating-requests.html
"""

import hashlib
import hmac
import os
import re
import xml.etree.ElementTree as ElementTree

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Iterator
from urllib.parse import quote, urlsplit

import requests

# Connecting, and waiting for the next answer
TIMEOUT_SECONDS = (10, 60)

# How long a link to a video works. Enough to watch it, and to download it over a slow connection.
LINK_SECONDS = 60 * 60

UNSIGNED = "UNSIGNED-PAYLOAD"

# Only files with such a name are ever deleted
KEY_PATTERN = re.compile(r"shorts/([0-9a-f]{32})/([0-9]{8}-[0-9]{6}-[0-9a-f]{6})\.mp4")


class StorageError(RuntimeError):
    """Raised when the bucket cannot be used. The details are only for the log."""


def get_key(user_id: str, draft_id: str) -> str:
    """
    Gets the name of a video in the bucket.

    Args:
        user_id (str): The ID of the user
        draft_id (str): The ID of the draft

    Returns:
        key (str): The name

    Raises:
        ValueError: If one of the IDs is not usable
    """
    key = f"shorts/{user_id}/{draft_id}.mp4"
    if not KEY_PATTERN.fullmatch(key):
        raise ValueError("That is not a video of a user.")
    return key


def _encode(values: dict[str, str]) -> str:
    """
    Writes a query in the only form that can be signed.

    Args:
        values (dict[str, str]): The parameters

    Returns:
        query (str): The sorted and encoded parameters
    """
    return "&".join(f"{quote(name, safe='')}={quote(values[name], safe='')}" for name in sorted(values))


@dataclass(frozen=True)
class Storage:
    """A bucket that understands the requests of Amazon S3."""

    endpoint: str
    bucket: str
    access_key: str
    secret_key: str = field(repr=False)
    region: str = "auto"

    @classmethod
    def from_environment(cls) -> "Storage | None":
        """
        Reads the bucket from the environment.

        Returns:
            storage (Storage | None): The bucket, None if there is none

        Raises:
            StorageError: If it is not complete
        """
        values = {
            name: os.environ.get(f"MPV2_STORAGE_{name.upper()}", "").strip()
            for name in ("endpoint", "bucket", "access_key", "secret_key")
        }
        if not any(values.values()):
            return None
        missing = [f"MPV2_STORAGE_{name.upper()}" for name, value in values.items() if not value]
        if missing:
            raise StorageError(f"The storage for the videos is not complete. Set {', '.join(missing)}.")
        values["endpoint"] = values["endpoint"].rstrip("/")
        parts = urlsplit(values["endpoint"])
        if parts.scheme != "https" or not parts.netloc or parts.path:
            raise StorageError("MPV2_STORAGE_ENDPOINT must be an address like https://<account>.r2.cloudflarestorage.com, "
                               "without the name of the bucket.")
        return cls(**values, region=os.environ.get("MPV2_STORAGE_REGION", "").strip() or cls.region)

    def _sign(self, method: str, path: str, query: str, headers: dict[str, str], payload: str, now: datetime) -> str:
        """
        Calculates the signature of a request.

        Args:
            method (str): The HTTP method
            path (str): The encoded path
            query (str): What _encode() returned
            headers (dict[str, str]): The signed headers, with small letters
            payload (str): The hash of the body
            now (datetime): The time in UTC

        Returns:
            signature (str): The signature
        """
        lines = [method, path, query, *(f"{name}:{headers[name]}" for name in sorted(headers)), "",
                 ";".join(sorted(headers)), payload]
        request = hashlib.sha256("\n".join(lines).encode()).hexdigest()
        text = "\n".join(["AWS4-HMAC-SHA256", now.strftime("%Y%m%dT%H%M%SZ"), self._get_scope(now), request])
        key = f"AWS4{self.secret_key}".encode()
        for part in (now.strftime("%Y%m%d"), self.region, "s3", "aws4_request"):
            key = hmac.new(key, part.encode(), hashlib.sha256).digest()
        return hmac.new(key, text.encode(), hashlib.sha256).hexdigest()

    def _get_scope(self, now: datetime) -> str:
        """
        Gets what a signature is valid for.

        Args:
            now (datetime): The time in UTC

        Returns:
            scope (str): The day, the region and the service
        """
        return f"{now:%Y%m%d}/{self.region}/s3/aws4_request"

    def _request(self, method: str, key: str = "", query: dict[str, str] | None = None, **options) -> requests.Response:
        """
        Sends a request.

        Args:
            method (str): The HTTP method
            key (str): The name of the file, empty for the bucket itself
            query (dict[str, str] | None): The parameters
            **options: For requests

        Returns:
            response (requests.Response): The answer

        Raises:
            StorageError: If it did not work
        """
        now = datetime.now(timezone.utc)
        path, text = quote(f"/{self.bucket}/{key}" if key else f"/{self.bucket}"), _encode(query or {})
        headers = {
            "host": urlsplit(self.endpoint).netloc,
            "x-amz-content-sha256": UNSIGNED,
            "x-amz-date": now.strftime("%Y%m%dT%H%M%SZ"),
        }
        signature = self._sign(method, path, text, headers, UNSIGNED, now)
        headers["authorization"] = (
            f"AWS4-HMAC-SHA256 Credential={self.access_key}/{self._get_scope(now)}, "
            f"SignedHeaders=host;x-amz-content-sha256;x-amz-date, Signature={signature}"
        )
        try:
            response = requests.request(
                method, f"{self.endpoint}{path}{f'?{text}' if text else ''}", timeout=TIMEOUT_SECONDS,
                allow_redirects=False, headers=headers | options.pop("headers", {}), **options,
            )
        except requests.RequestException as err:
            raise StorageError(f"{method} did not work: {type(err).__name__}") from err
        if not response.ok or response.is_redirect:
            code = re.search(r"<Code>(\w+)</Code>", response.text)
            raise StorageError(f"{method} did not work: {response.status_code} {code[1] if code else ''}".strip())
        return response

    def upload(self, path: str, key: str) -> None:
        """
        Copies a video into the bucket.

        Args:
            path (str): The file
            key (str): What get_key() returned

        Returns:
            None

        Raises:
            StorageError: If it did not arrive
        """
        try:
            with open(path, "rb") as file:
                self._request("PUT", key, data=file, headers={"content-type": "video/mp4"})
        except OSError as err:
            raise StorageError(f"The video cannot be read: {err}") from err

    def delete(self, key: str) -> None:
        """
        Deletes a video. It does not have to exist.

        Args:
            key (str): What get_key() returned

        Returns:
            None

        Raises:
            StorageError: If it did not work
        """
        self._request("DELETE", key)

    def list_keys(self, prefix: str = "shorts/") -> Iterator[str]:
        """
        Gets the names of the videos.

        Args:
            prefix (str): How the names start

        Returns:
            keys (Iterator[str]): The names

        Raises:
            StorageError: If it did not work
        """
        query = {"list-type": "2", "prefix": prefix}
        while True:
            try:
                root = ElementTree.fromstring(self._request("GET", query=query).content)
            except ElementTree.ParseError as err:
                raise StorageError("The list of the videos cannot be read.") from err
            for element in root.iterfind("{*}Contents/{*}Key"):
                yield element.text or ""
            token = root.findtext("{*}NextContinuationToken")
            if not token:
                return
            query["continuation-token"] = token

    def create_link(self, key: str, file_name: str = "") -> str:
        """
        Creates an address that shows a video to whoever has it, for LINK_SECONDS.

        Args:
            key (str): What get_key() returned
            file_name (str): Downloads the video with this name instead of playing it

        Returns:
            url (str): The address
        """
        now = datetime.now(timezone.utc)
        path = quote(f"/{self.bucket}/{key}")
        values = {
            "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
            "X-Amz-Credential": f"{self.access_key}/{self._get_scope(now)}",
            "X-Amz-Date": now.strftime("%Y%m%dT%H%M%SZ"),
            "X-Amz-Expires": str(LINK_SECONDS),
            "X-Amz-SignedHeaders": "host",
        }
        if file_name:
            values["response-content-disposition"] = f"attachment; filename*=UTF-8''{quote(file_name, safe='')}"
        query = _encode(values)
        signature = self._sign("GET", path, query, {"host": urlsplit(self.endpoint).netloc}, UNSIGNED, now)
        return f"{self.endpoint}{path}?{query}&X-Amz-Signature={signature}"
