"""Bounded retries for the Open WebUI fixture checks."""

import time
import urllib.error
import urllib.request
from http import HTTPStatus

_ATTEMPTS = 3
_SERVER_ERRORS = range(500, 600)


def fetch_source(url: str) -> str:
    for attempt in range(1, _ATTEMPTS):
        try:
            return _read(url)
        except urllib.error.HTTPError as exc:
            if exc.code != HTTPStatus.TOO_MANY_REQUESTS and exc.code not in _SERVER_ERRORS:
                raise
            exc.close()
            time.sleep(attempt)
    return _read(url)


def _read(url: str) -> str:
    with urllib.request.urlopen(url, timeout=30) as response:
        return response.read().decode()
