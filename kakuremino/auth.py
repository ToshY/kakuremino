"""Optional API-key authentication.

Enabled when ``KAKUREMINO_API_KEYS`` holds a comma-separated list of keys; disabled (anyone may
call the API) when it is unset or empty. Keys are sent as ``Authorization: Bearer <key>``, in the
path for the FlareSolverr-compatible API, or as the forward proxy's Basic password.
"""

import hmac
import os
import re
from typing import Annotated

from fastapi import HTTPException, Security, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

API_KEYS_ENV_VAR = "KAKUREMINO_API_KEYS"
# Keys go in URLs (the FlareSolverr API's path, proxy URLs), so only characters that need no encoding.
KEY_PATTERN = re.compile(r"[A-Za-z0-9_-]+")
# Nothing limits how often a key may be tried, so its length is what keeps it from being guessed.
MIN_KEY_LENGTH = 32
CREATE_KEY_HINT = "create one with: openssl rand -hex 32"

_bearer_scheme = HTTPBearer(auto_error=False, bearerFormat="API key")


class InvalidApiKey(ValueError):
    """A configured key that would break in a URL or is too short."""


def _parse_keys() -> list[str]:
    raw = os.environ.get(API_KEYS_ENV_VAR, "")
    return [key.strip() for key in raw.split(",") if key.strip()]


def _load_keys() -> set[str]:
    return set(_parse_keys())


def check_keys() -> None:
    """Errors name a key by its position, never show it."""
    for number, key in enumerate(_parse_keys(), start=1):
        if not KEY_PATTERN.fullmatch(key):
            raise InvalidApiKey(
                f"{API_KEYS_ENV_VAR}: key {number} has characters other than letters, digits,"
                f" '-' and '_' (keys go in URLs); {CREATE_KEY_HINT}"
            )
        if len(key) < MIN_KEY_LENGTH:
            raise InvalidApiKey(
                f"{API_KEYS_ENV_VAR}: key {number} is shorter than {MIN_KEY_LENGTH} characters;"
                f" {CREATE_KEY_HINT}"
            )


def keys_configured() -> bool:
    return bool(_load_keys())


def is_valid_key(presented: str) -> bool:
    # Constant time against every key; bytes, since compare_digest refuses non-ASCII str.
    candidate = presented.encode()
    return any(hmac.compare_digest(candidate, key.encode()) for key in _load_keys())


async def require_api_key(
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Security(_bearer_scheme)
    ],
) -> None:
    if not keys_configured():
        return
    if not is_valid_key(credentials.credentials if credentials else ""):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid API key.",
            headers={"WWW-Authenticate": 'Bearer realm="kakuremino"'},
        )
