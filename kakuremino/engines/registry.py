"""Engine types: the built-ins plus plugins from the `kakuremino.engines` entry-point group.

A plugin package declares, e.g. in its pyproject.toml:

    [project.entry-points."kakuremino.engines"]
    camoufox = "kakuremino_camoufox:ENGINE"

where `ENGINE` is a `kakuremino.core.engine.EngineType`. The entry point's name is the `type` used in
the config file.
"""

from functools import cache
from importlib.metadata import entry_points
from typing import Any

from kakuremino.core.engine import EngineConfigBase, EngineType
from kakuremino.engines.curl_cffi_engine import CurlCffiEngine, CurlCffiEngineConfig
from kakuremino.engines.flaresolverr_engine import (
    FlareSolverrEngine,
    FlareSolverrEngineConfig,
)
from kakuremino.engines.kakuremino_engine import (
    KakureminoEngine,
    KakureminoEngineConfig,
)

ENTRY_POINT_GROUP = "kakuremino.engines"

BUILTIN: dict[str, EngineType[Any]] = {
    "curl_cffi": EngineType(CurlCffiEngineConfig, CurlCffiEngine),
    "flaresolverr": EngineType(FlareSolverrEngineConfig, FlareSolverrEngine),
    "kakuremino": EngineType(KakureminoEngineConfig, KakureminoEngine),
}


@cache
def engine_types() -> dict[str, EngineType[Any]]:
    types = dict(BUILTIN)
    for entry_point in entry_points(group=ENTRY_POINT_GROUP):
        if entry_point.name in types:
            raise RuntimeError(
                f"engine plugin {entry_point.value!r} uses the name {entry_point.name!r}, "
                "which is already taken"
            )
        try:
            engine_type = entry_point.load()
        except Exception as e:
            raise RuntimeError(
                f"cannot load engine plugin {entry_point.name!r} ({entry_point.value}): {e}"
            ) from e
        if not isinstance(engine_type, EngineType) or not issubclass(
            engine_type.config, EngineConfigBase
        ):
            raise TypeError(
                f"engine plugin {entry_point.name!r} ({entry_point.value}) must be an EngineType "
                "whose config subclasses EngineConfigBase"
            )
        types[entry_point.name] = engine_type
    return types


def parse_engine_config(name: str, raw: Any) -> EngineConfigBase:
    if isinstance(raw, EngineConfigBase):
        return raw
    if not isinstance(raw, dict) or "type" not in raw:
        raise ValueError(f"engine {name!r} needs a 'type'")
    types = engine_types()
    engine_type = types.get(raw["type"])
    if engine_type is None:
        raise ValueError(
            f"engine {name!r} has unknown type {raw['type']!r}; known types: {sorted(types)}"
        )
    config: EngineConfigBase = engine_type.config.model_validate(raw)
    return config
