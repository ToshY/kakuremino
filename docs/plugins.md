# Engine plugins

Besides the built-in `curl_cffi` and `flaresolverr` engines, Kakuremino loads engine types from installed
Python packages, through the `kakuremino.engines` [entry point](https://packaging.python.org/en/latest/specifications/entry-points/)
group. The entry point's name is the `type` you use in the [config file](configuration.md).

## Writing a plugin

A plugin provides two things, wrapped in an `EngineType`:

- a **settings model**: a subclass of `EngineConfigBase` (a Pydantic model that rejects unknown keys) with
  `type` narrowed to the plugin's name;
- an **engine**: built from those settings and `allow_private_targets`, with an async `fetch` method that
  takes a `FetchRequest` and returns an `EngineResponse`.

```python title="kakuremino_echo/__init__.py"
from typing import Literal

from kakuremino.core.engine import EngineConfigBase, EngineError, EngineType
from kakuremino.core.models import EngineResponse, FetchRequest
from kakuremino.core.safety import check_target


class EchoConfig(EngineConfigBase):
    type: Literal["echo"] = "echo"
    greeting: str = "hello"


class EchoEngine:
    def __init__(self, config: EchoConfig, allow_private_targets: bool):
        self.config = config
        self.allow_private_targets = allow_private_targets

    async def fetch(self, request: FetchRequest) -> EngineResponse:
        # Required: refuse private targets unless the config allows them.
        await check_target(str(request.url), self.allow_private_targets)
        body = f"{self.config.greeting} from a plugin: {request.url}".encode()
        return EngineResponse(str(request.url), 200, {"content-type": "text/plain"}, body)


ENGINE = EngineType(EchoConfig, EchoEngine)
```

```toml title="pyproject.toml"
[project]
name = "kakuremino-echo"
version = "0.1.0"
dependencies = ["kakuremino"]

[project.entry-points."kakuremino.engines"]
echo = "kakuremino_echo:ENGINE"
```

Kakuremino ships its type information (`py.typed`), so mypy and pyright check a plugin against it.

Rules for engines:

- Call `check_target` before connecting, and again for every redirect you follow yourself. Connect to the
  URL as `normalize_url` writes it (also in `kakuremino.core.safety`), since that is the form the check reads,
  and to the returned `address` when it's set.
- Raise `EngineError` when you get no response (connection error, timeout): the router then tries the
  next engine. Return blocked responses as they are; the router detects blocks itself.
- Return the body decoded (no `content-encoding`), with lower-case header names, and each `Set-Cookie`
  value in `EngineResponse.cookies`.

A plugin can't reuse a built-in name, and Kakuremino refuses to start if a plugin fails to load.

### Using a proxy pool

A plugin can send its requests through a [proxy pool](proxy-pools.md), like the built-in engines. It opts in
with two things:

- a `proxy_pool` field in its settings model: `proxy_pool: str | None = None`;
- a `fetch` that also takes the proxy, as a keyword argument: `async def fetch(self, request, proxy=None)`.

Kakuremino then picks a proxy from the pool for every attempt (rotation, retries through the next proxy) and
passes its URL, credentials included, as `proxy`. When the proxy itself fails, raise
`EngineError(message, proxy_problem="unreachable")` (it can't be reached) or `proxy_problem="refused"` (it
refused the login), so Kakuremino benches that proxy; any other error leaves the proxy alone. Without the
field, `proxy_pool` in a plugin's settings is an error.

### A health check

A plugin that depends on something else (a service, a browser) can say whether that is up, with an optional
method on the engine:

```python
async def health(self) -> str | None:
    ...  # None when fine; otherwise raise EngineError, or return the problem as a string
```

[`GET /api/v1/engines/health`](getting-started.md#get-apiv1engineshealth) and `kakuremino engines --health`
call it, with a 20-second limit. Without it, the plugin's `healthy` is `null`. Keep credentials out of the
message: it is shown and logged.

## Using a plugin

Install it into an image based on Kakuremino's. That image is distroless: it has no shell and no
pip, so install with [uv](https://docs.astral.sh/uv/)'s standalone binary and an exec-form `RUN`, into
Kakuremino's virtual environment `/opt/venv`:

```dockerfile title="Dockerfile"
FROM ghcr.io/toshy/kakuremino:1
COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /uv
USER root
RUN ["/uv", "pip", "install", "--python", "/opt/venv/bin/python", "--no-cache", "kakuremino-echo"]
USER nobody
```

Then use its type in the config, like a built-in:

=== "`kakuremino.toml`"

    ```toml
    [engines]
    echo = { type = "echo", greeting = "hi" }

    [[routes]]
    hosts = ["*"]
    chain = ["echo"]
    ```

=== "`kakuremino.yaml`"

    ```yaml
    engines:
      echo: { type: echo, greeting: hi }
    routes:
      - hosts: ["*"]
        chain: [echo]
    ```

`GET /api/v1/engines` lists it with its settings.
