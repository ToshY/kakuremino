import time
from datetime import UTC, datetime
from email.utils import format_datetime, parsedate_to_datetime
from typing import Any

# Expiry times outside 1970 to 9999 can't be written as a cookie date (or a datetime).
LATEST_EXPIRY = 253402300799  # 9999-12-31T23:59:59Z


def to_set_cookie(cookie: dict[str, Any]) -> str:
    parts = [f"{cookie['name']}={cookie.get('value', '')}"]
    if cookie.get("domain"):
        parts.append(f"Domain={cookie['domain']}")
    parts.append(f"Path={cookie.get('path') or '/'}")
    if cookie.get("expiry") is not None:
        expires = datetime.fromtimestamp(_in_range(int(cookie["expiry"])), UTC)
        parts.append(f"Expires={format_datetime(expires, usegmt=True)}")
    if cookie.get("secure"):
        parts.append("Secure")
    if cookie.get("httpOnly"):
        parts.append("HttpOnly")
    if cookie.get("sameSite"):
        parts.append(f"SameSite={cookie['sameSite']}")
    return "; ".join(parts)


def to_flaresolverr(set_cookie: str, host: str) -> dict[str, Any] | None:
    first, *attributes = [part.strip() for part in set_cookie.split(";")]
    name, _, value = first.partition("=")
    if not name.strip():
        return None
    attrs = {}
    for attribute in attributes:
        key, _, attr_value = attribute.partition("=")
        attrs[key.strip().lower()] = attr_value.strip()

    cookie: dict[str, Any] = {"domain": (attrs.get("domain") or host).lstrip(".")}
    expiry = _expiry(attrs)
    if expiry is not None:
        cookie["expiry"] = expiry
    cookie |= {
        "httpOnly": "httponly" in attrs,
        "name": name.strip(),
        "path": attrs.get("path") or "/",
        # Browsers treat a cookie without SameSite as Lax, and FlareSolverr reports it that way.
        "sameSite": (attrs.get("samesite") or "Lax").capitalize(),
        "secure": "secure" in attrs,
        "value": value.strip(),
    }
    return cookie


def _expiry(attrs: dict[str, str]) -> int | None:
    max_age = attrs.get("max-age", "")
    # isdigit() alone accepts digits such as "²" that int() refuses.
    if max_age.lstrip("-").isascii() and max_age.lstrip("-").isdigit():
        return _in_range(int(time.time()) + int(max_age))
    if attrs.get("expires"):
        try:
            return _in_range(int(parsedate_to_datetime(attrs["expires"]).timestamp()))
        except (TypeError, ValueError):
            return None
    return None


def _in_range(timestamp: int) -> int:
    return min(max(timestamp, 0), LATEST_EXPIRY)
