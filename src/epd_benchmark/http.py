"""Small read-only HTTP client with host allowlists and bounded downloads."""

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests


class PublicHttpClient:
    """Access only explicitly allowed HTTPS hosts used by an official adapter."""

    def __init__(
        self,
        allowed_hosts: set[str],
        *,
        timeout: float = 60,
        retries: int = 3,
        max_download_bytes: int = 100 * 1024 * 1024,
    ):
        self.allowed_hosts = {host.casefold() for host in allowed_hosts}
        self.timeout = timeout
        self.retries = retries
        self.max_download_bytes = max_download_bytes
        self.session = requests.Session()

    def _validate_url(self, url: str) -> None:
        parsed = urlparse(url)
        if parsed.scheme.casefold() != "https":
            raise ValueError(f"Only HTTPS source URLs are allowed: {url}")
        if (parsed.hostname or "").casefold() not in self.allowed_hosts:
            raise ValueError(f"Source host is not allowed by this adapter: {parsed.hostname}")

    def _request(self, url: str, accept: str) -> requests.Response:
        self._validate_url(url)
        last_error: Exception | None = None
        for attempt in range(self.retries):
            response: requests.Response | None = None
            try:
                response = self.session.get(
                    url,
                    headers={
                        "Accept": accept,
                        "User-Agent": "gwp-predictor-epd-benchmark/0.1 (research evaluation)",
                    },
                    timeout=self.timeout,
                    stream=True,
                )
                self._validate_url(response.url)
                response.raise_for_status()
                return response
            except (requests.RequestException, ValueError) as exc:
                last_error = exc
                if isinstance(response, requests.Response):
                    retryable = response.status_code >= 500
                    response.close()
                else:
                    retryable = True
                if not retryable or attempt == self.retries - 1:
                    raise
            time.sleep(2**attempt)
        raise RuntimeError(f"Unable to retrieve {url}") from last_error

    def get_json(self, url: str) -> dict[str, Any]:
        """Retrieve a bounded JSON object."""

        payload = bytearray()
        with self._request(url, "application/json") as response:
            for chunk in response.iter_content(1024 * 1024):
                payload.extend(chunk)
                if len(payload) > self.max_download_bytes:
                    raise ValueError(f"JSON response exceeded size limit: {url}")
        data = json.loads(payload.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"Expected a JSON object from {url}")
        return data

    def download_pdf(self, url: str, destination: Path) -> str:
        """Atomically download and validate a bounded PDF; return its SHA-256."""

        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_suffix(destination.suffix + ".part")
        digest = hashlib.sha256()
        total = 0
        prefix = b""
        try:
            with self._request(url, "application/pdf") as response, temporary.open("wb") as stream:
                for chunk in response.iter_content(1024 * 1024):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > self.max_download_bytes:
                        raise ValueError(f"PDF exceeded size limit: {url}")
                    if len(prefix) < 5:
                        prefix += chunk[: 5 - len(prefix)]
                    digest.update(chunk)
                    stream.write(chunk)
            if prefix != b"%PDF-":
                raise ValueError(f"The official source URL did not return a PDF: {url}")
            os.replace(temporary, destination)
        finally:
            if temporary.exists():
                temporary.unlink()
        return digest.hexdigest()
