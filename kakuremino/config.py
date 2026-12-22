import copy
import json
import logging
import os
import re
import tomllib
from collections.abc import Mapping
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    SerializeAsAny,
    field_validator,
    model_validator,
)

from kakuremino.core.engine import EngineConfigBase
from kakuremino.core.proxy_pool import check_proxy_url, proxy_label
from kakuremino.engines.curl_cffi_engine import CurlCffiEngineConfig
from kakuremino.engines.flaresolverr_engine import FLARESOLVERR_PROXY_SCHEMES
from kakuremino.engines.registry import parse_engine_config

CONFIG_ENV_VAR = "KAKUREMINO_CONFIG"

logger = logging.getLogger(__name__)


class Route(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    hosts: list[str] = Field(
        min_length=1, description="Host globs, e.g. '*.example.com'."
    )
    chain: list[str] = Field(min_length=1, description="Engine names, tried in order.")
    remember: bool = Field(
        default=True,
        description="Try the engine that last got through for a host first.",
    )
    remember_minutes: int = Field(
        default=60,
        ge=1,
        le=1440,
        description="How long an engine stays remembered, counted from when it was remembered.",
    )

    def matches(self, host: str) -> bool:
        return any(fnmatchcase(host.lower(), pattern.lower()) for pattern in self.hosts)


def _default_engines() -> dict[str, EngineConfigBase]:
    # Firefox first: in the benchmark it never did worse than Chrome; Chrome is the fallback.
    return {
        "firefox": CurlCffiEngineConfig(impersonate="firefox"),
        "chrome": CurlCffiEngineConfig(impersonate="chrome"),
    }


class LimitsConfig(BaseModel):
    """The response size limit is per engine: `max_response_mb`."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    request_body_mb: int = Field(
        default=16,
        ge=1,
        le=1024,
        description=(
            "Largest request body the API and the forward proxy accept, in MB"
            " (1024 × 1024 bytes); larger gets 413."
        ),
    )
    dns_timeout_seconds: float = Field(
        default=10, ge=1, le=120, description="How long a target's DNS lookup may take."
    )
    proxy_connections: int = Field(
        default=256,
        ge=1,
        le=10_000,
        description="Open forward-proxy client connections at most; more get 503.",
    )
    proxy_connections_per_client: int = Field(
        default=32,
        ge=1,
        le=10_000,
        description=(
            "Open forward-proxy connections per client IP address at most; more get 503. Keeps one"
            " client, with or without a key, from taking every connection."
        ),
    )


class ProxyConfig(BaseModel):
    """Off by default: it's a second open port."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    enabled: bool = False
    host: str = "0.0.0.0"
    port: int = Field(default=8080, ge=0, le=65535)
    # Unset: a new CA on every start, fine only for clients that don't verify (such as Mealie).
    ca_dir: Path | None = None


class UrlsSource(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    urls: list[str] = Field(min_length=1)

    @field_validator("urls")
    @classmethod
    def valid_proxy_urls(cls, urls: list[str]) -> list[str]:
        return [check_proxy_url(url) for url in urls]

    def templates(self) -> list[str]:
        return self.urls


class DnsSource(BaseModel):
    """Proxy URLs whose hostnames are resolved into one proxy per IP address."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    dns: str | list[str] = Field(
        description="One proxy URL or several, e.g. socks5://proxy.vpn.example:1080"
    )
    refresh_minutes: int = Field(default=60, ge=1, le=1440)
    ipv6: bool = Field(default=False, description="Also use the AAAA records.")

    @field_validator("dns")
    @classmethod
    def valid_proxy_urls(cls, urls: str | list[str]) -> str | list[str]:
        if isinstance(urls, str):
            return check_proxy_url(urls)
        if not urls:
            raise ValueError("give at least one proxy URL")
        return [check_proxy_url(url) for url in urls]

    def templates(self) -> list[str]:
        return [self.dns] if isinstance(self.dns, str) else self.dns


class ListSource(BaseModel):
    """One proxy per line, from a URL or a file, read again every refresh."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    # `list` in the config, renamed so it doesn't shadow the built-in.
    location: str = Field(
        alias="list", description="An http(s) URL or an absolute file path."
    )
    scheme: Literal["http", "https", "socks4", "socks5", "socks5h"] = Field(
        default="http",
        description="For lines in the form host:port or host:port:username:password.",
    )
    refresh_minutes: int = Field(default=60, ge=1, le=1440)

    @field_validator("location")
    @classmethod
    def url_or_path(cls, location: str) -> str:
        if location.startswith(("http://", "https://", "/")):
            return location
        raise ValueError(
            "use an http(s) URL or an absolute file path (a file:// value is replaced by the "
            "file's content when the config loads, so give the path itself)"
        )

    def templates(self) -> list[str]:
        return []


class NordVpnOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    countries: list[str] = Field(
        default_factory=list, description="ISO country codes, e.g. SE; empty: all."
    )
    max_load: int = Field(
        default=50,
        ge=1,
        le=100,
        description="Prefer servers at or below this load (%).",
    )
    refresh_minutes: int = Field(default=60, ge=1, le=1440)
    protocol: Literal["socks5", "https"] = Field(
        default="socks5",
        description="socks5: the SOCKS5 servers; https: the far more numerous HTTPS proxy servers.",
    )

    @field_validator("countries")
    @classmethod
    def country_codes(cls, codes: list[str]) -> list[str]:
        for code in codes:
            if len(code) != 2 or not code.isalpha():
                raise ValueError(f"{code!r} is not a two-letter country code")
        return [code.upper() for code in codes]


class NordVpnSource(BaseModel):
    """NordVPN's SOCKS5 or HTTPS proxy servers, from its server list; uses the pool's credentials."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    nordvpn: NordVpnOptions = Field(default_factory=NordVpnOptions)

    def templates(self) -> list[str]:
        return []


class ProxyPoolConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    # Applied to every proxy of the pool that has no credentials in its own URL.
    username: str | None = None
    password: SecretStr | None = None
    sources: list[UrlsSource | DnsSource | NordVpnSource | ListSource] = Field(
        min_length=1
    )
    rotation: Literal["random", "round_robin", "sticky"] = "random"
    sticky_minutes: int = Field(
        default=30,
        ge=1,
        le=1440,
        description="sticky: keep a target host on its proxy this long after its last use.",
    )
    refusal_scope: Literal["proxy", "pool"] = Field(
        default="proxy",
        description="What a login refusal benches: that proxy, or the whole pool.",
    )

    @model_validator(mode="after")
    def username_with_password(self) -> "ProxyPoolConfig":
        if (self.username is None) != (self.password is None):
            raise ValueError("set both username and password, or neither")
        if self.username is None and any(
            isinstance(source, NordVpnSource) for source in self.sources
        ):
            raise ValueError(
                "a nordvpn source needs the pool's username and password "
                "(NordVPN's service credentials)"
            )
        if self.username is not None and any(
            isinstance(source, ListSource) and source.location.startswith("http://")
            for source in self.sources
        ):
            # Anyone on the way could add a proxy of their own to the list, and get the credentials.
            raise ValueError(
                "a list in a pool with a username and password must come from an https:// "
                "URL or a file"
            )
        return self

    def urls(self) -> list[str]:
        """Fixed URLs and DNS templates, without the pool's credentials."""
        return [url for source in self.sources for url in source.templates()]


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    allow_private_targets: bool = False
    proxy: ProxyConfig = Field(default_factory=ProxyConfig)
    limits: LimitsConfig = Field(default_factory=LimitsConfig)
    proxy_pools: dict[str, ProxyPoolConfig] = Field(default_factory=dict)
    # SerializeAsAny: each engine dumps with its own type's fields.
    engines: dict[str, SerializeAsAny[EngineConfigBase]] = Field(
        default_factory=_default_engines
    )
    # Not given: one `*` route over every engine, in definition order (default_route). Given, even
    # as an empty list: exactly those routes.
    routes: list[Route] = Field(default_factory=list)

    @field_validator("engines", mode="before")
    @classmethod
    def parse_engines(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        return {name: parse_engine_config(name, raw) for name, raw in value.items()}

    @model_validator(mode="after")
    def default_route(self) -> "Config":
        if "routes" not in self.model_fields_set and self.engines:
            self.routes = [Route(hosts=["*"], chain=list(self.engines))]
        return self

    @model_validator(mode="after")
    def engines_use_known_pools(self) -> "Config":
        for name, engine in self.engines.items():
            pool_name = getattr(engine, "proxy_pool", None)
            if pool_name is None:
                continue
            pool = self.proxy_pools.get(pool_name)
            if pool is None:
                raise ValueError(
                    f"engine {name!r} uses unknown proxy pool {pool_name!r}"
                )
            if engine.type == "flaresolverr":
                if pool.username is not None:
                    raise ValueError(
                        f"engine {name!r}: pool {pool_name!r} has credentials, which "
                        "FlareSolverr ignores per request"
                    )
                if any(isinstance(s, ListSource) for s in pool.sources):
                    raise ValueError(
                        f"engine {name!r}: pool {pool_name!r} has a list source, whose proxies "
                        "are only known at runtime; FlareSolverr can't use https proxies or "
                        "credentials per request"
                    )
                for url in pool.urls():
                    _check_flaresolverr_proxy(name, pool_name, url)
        return self

    @model_validator(mode="after")
    def chains_use_known_engines(self) -> "Config":
        for route in self.routes:
            unknown = [name for name in route.chain if name not in self.engines]
            if unknown:
                raise ValueError(
                    f"route {route.hosts} uses unknown engine(s) {unknown}"
                )
        return self

    def route_for(self, host: str) -> Route | None:
        return next((route for route in self.routes if route.matches(host)), None)


def _check_flaresolverr_proxy(engine: str, pool: str, url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme not in FLARESOLVERR_PROXY_SCHEMES:
        raise ValueError(
            f"engine {engine!r}: FlareSolverr can't use {proxy_label(url)!r} from pool "
            f"{pool!r}; it supports http://, socks4:// and socks5://"
        )
    if parts.username or parts.password:
        raise ValueError(
            f"engine {engine!r}: pool {pool!r} has proxies with credentials, which "
            "FlareSolverr ignores per request"
        )


def load_config(path: Path | None = None) -> Config:
    """Build the config: defaults, then the file (`path` or $KAKUREMINO_CONFIG), then the
    KAKUREMINO_<SETTING>__... environment variables; then resolve env:// and file:// values.
    """
    if path is None and os.environ.get(CONFIG_ENV_VAR):
        path = Path(os.environ[CONFIG_ENV_VAR])
    data: dict[str, Any] = substitute_env(_read_file(path)) if path else {}

    data, names = apply_env(data, os.environ)
    if names:
        logger.info("settings from the environment: %s", ", ".join(names))
    return Config.model_validate(resolve_references(data))


def _read_file(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    data: Any
    match path.suffix.lower():
        case ".toml":
            data = tomllib.loads(text)
        case ".yaml" | ".yml":
            data = yaml.safe_load(text) or {}
        case _:
            raise ValueError(f"{path}: config must be a .toml, .yaml or .yml file")
    if not isinstance(data, dict):
        raise TypeError(f"{path}: the config must be a mapping of settings")
    return data


ENV_PREFIX = "KAKUREMINO_"
ENV_SEPARATOR = "__"


def apply_env(
    data: dict[str, Any], environ: Mapping[str, str]
) -> tuple[dict[str, Any], list[str]]:
    """`data` with the KAKUREMINO_<SETTING>[__<KEY>...] variables applied, and the names of those.

    Only variables whose first part is a top-level setting count. Others without `__` are ignored
    (KAKUREMINO_CONFIG, KAKUREMINO_API_KEYS, or a user's own secrets); others with `__` are an error,
    since they look like a mistyped setting. Numeric parts index lists (`ROUTES__0__CHAIN__0`).
    Variables are applied sorted by path, numbers by value, so a whole list or map (JSON) comes
    before the variables that change its entries, and index 2 comes after index 1.
    """
    variables = []
    for name in environ:
        if not name.startswith(ENV_PREFIX):
            continue
        path = [part.lower() for part in name[len(ENV_PREFIX) :].split(ENV_SEPARATOR)]
        if path[0] not in Config.model_fields:
            if len(path) > 1:
                raise ValueError(
                    f"{name}: {path[0]!r} is not a setting; settings are "
                    f"{', '.join(Config.model_fields)}"
                )
            continue
        if any(not part for part in path):
            raise ValueError(f"{name}: empty part between {ENV_SEPARATOR!r} separators")
        variables.append((path, name))
    variables.sort(key=lambda variable: [_path_order(part) for part in variable[0]])

    data = copy.deepcopy(data)
    for path, name in variables:
        _set_path(data, path, _env_value(environ[name]), name)
    return data, [name for _, name in variables]


def _path_order(part: str) -> tuple[int, int, str]:
    return (0, int(part), "") if part.isdigit() else (1, 0, part)


def _env_value(value: str) -> Any:
    # Lists and maps as JSON; everything else stays a string that Pydantic converts.
    if value.lstrip().startswith(("[", "{")):
        try:
            return json.loads(value)
        except json.JSONDecodeError as e:
            raise ValueError(f"invalid JSON in environment value: {e}") from e
    return value


def _set_path(data: dict[str, Any], path: list[str], value: Any, name: str) -> None:
    """Creates maps and lists on the way; a map merges into an existing map."""
    parent: Any = data
    for depth, part in enumerate(path):
        key: str | int = part
        if isinstance(parent, list):
            key = _list_index(parent, part, name)
            current = parent[key]
        elif isinstance(parent, dict):
            current = parent.get(key)
        else:
            raise TypeError(f"{name}: can't set {part!r} inside a single value")
        if depth == len(path) - 1:
            if isinstance(current, dict) and isinstance(value, dict):
                value = _merge(current, value)
            parent[key] = value
        else:
            if current is None:
                current = [] if path[depth + 1].isdigit() else {}
                parent[key] = current
            parent = current


def _list_index(items: list[Any], part: str, name: str) -> int:
    """One past the end adds an entry."""
    if not part.isdigit():
        raise ValueError(f"{name}: {part!r} is not a list index (0, 1, ...)")
    index = int(part)
    if index > len(items):
        raise ValueError(
            f"{name}: index {index} skips entries; the list has {len(items)} so far"
        )
    if index == len(items):
        items.append(None)
    return index


def _merge(base: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def resolve_references(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: resolve_references(item) for key, item in value.items()}
    if isinstance(value, list):
        return [resolve_references(item) for item in value]
    if not isinstance(value, str):
        return value
    if value.startswith("env://"):
        name = value.removeprefix("env://")
        if name not in os.environ:
            raise ValueError(f"config refers to env://{name}, but {name} is not set")
        return os.environ[name]
    if value.startswith("file://"):
        file_path = Path(value.removeprefix("file://"))
        try:
            return file_path.read_text(encoding="utf-8").rstrip("\n")
        except OSError as e:
            raise ValueError(
                f"config refers to file://{file_path}: {e.strerror}"
            ) from e
    return value


# `$${` is an escaped literal `${`; `${NAME}` is a reference to an environment variable.
_ENV_REFERENCE = re.compile(r"\$\$\{|\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def substitute_env(value: Any) -> Any:
    """`$${` writes a literal `${`. An unset variable is an error, so a typo can't silently become
    an empty password."""
    if isinstance(value, dict):
        return {key: substitute_env(item) for key, item in value.items()}
    if isinstance(value, list):
        return [substitute_env(item) for item in value]
    if not isinstance(value, str):
        return value

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name is None:
            return "${"
        if name not in os.environ:
            raise ValueError(f"config refers to ${{{name}}}, but {name} is not set")
        return os.environ[name]

    return _ENV_REFERENCE.sub(replace, value)
