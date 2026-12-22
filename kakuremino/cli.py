import asyncio
import sys
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

import click

from kakuremino import __version__
from kakuremino.auth import InvalidApiKey, check_keys
from kakuremino.config import CONFIG_ENV_VAR, load_config

if TYPE_CHECKING:
    from pydantic import ValidationError

    from kakuremino.core.models import FetchRequest
    from kakuremino.schemas import ProbeResponse

config_option = click.option(
    "--config",
    "config_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    envvar=CONFIG_ENV_VAR,
    help=f"TOML or YAML config file (default: ${CONFIG_ENV_VAR}, else built-in defaults).",
)


@click.group(help="Kakuremino: an invisibility cloak for your HTTP requests.")
@click.version_option(__version__, prog_name="kakuremino")
def cli() -> None:
    pass


@cli.command(help="Run the API server.")
@click.option("--host", default="0.0.0.0", show_default=True)
@click.option("--port", default=8000, show_default=True)
@click.option("--reload", is_flag=True, help="Enable auto-reload (development).")
def serve(host: str, port: int, reload: bool) -> None:
    import uvicorn

    from kakuremino.log import configure_logging

    configure_logging()
    # Fail fast on broken keys or config, before uvicorn starts.
    try:
        check_keys()
    except InvalidApiKey as error:
        raise CommandError(str(error)) from None
    load_config()
    # Requests are logged by kakuremino.access; uvicorn's other messages use the same handler.
    uvicorn.run(
        "kakuremino.api:app_factory",
        factory=True,
        host=host,
        port=port,
        reload=reload,
        log_config=None,
        access_log=False,
    )


class CommandError(click.ClickException):
    """An error before or instead of a fetch result: exit code 2 (1 means "still blocked")."""

    exit_code = 2


def _read_request(value: str) -> str:
    if value == "-":
        return sys.stdin.read()
    path = Path(value)
    if not value.lstrip().startswith("{") and path.is_file():
        return path.read_text(encoding="utf-8")
    return value


def _fetch_request(url: str | None, request_json: str | None) -> "FetchRequest":
    from pydantic import ValidationError

    from kakuremino.core.models import FetchRequest

    if (url is None) == (request_json is None):
        raise CommandError("give either a URL or --request, not both or neither")
    try:
        if request_json is not None:
            return FetchRequest.model_validate_json(_read_request(request_json))
        return FetchRequest.model_validate({"url": url})
    except ValidationError as e:
        raise CommandError(f"invalid request: {_problems(e)}") from e


def _problems(error: "ValidationError") -> str:
    # Field and reason only: the request may carry secrets (headers), so no input values.
    return "; ".join(
        f"{'.'.join(str(p) for p in err['loc']) or 'request'}: {err['msg']}"
        for err in error.errors(include_input=False)
    )


@cli.command(
    help="Fetch a URL (or a full request, as POST /api/v1/fetch takes it). The body goes to stdout, "
    "the attempts to stderr; --json prints the same answer as POST /api/v1/fetch instead. Exit codes: "
    "0 got through, 1 still blocked, 2 error."
)
@click.argument("url", required=False)
@config_option
@click.option(
    "-r",
    "--request",
    "request_json",
    metavar="JSON|FILE|-",
    help="The request as JSON (as POST /api/v1/fetch takes it), a file holding it, or - for stdin.",
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="Print the answer of POST /api/v1/fetch (status, headers, body, attempts) as JSON.",
)
@click.option(
    "-o", "--output", type=click.File("wb"), default="-", help="Write the output here."
)
@click.option(
    "-e",
    "--engine",
    "engines",
    multiple=True,
    help="Use these engines (repeatable, in order) instead of the matching route; the same as"
    " the request's `engines`.",
)
def fetch(
    url: str | None,
    config_path: Path | None,
    request_json: str | None,
    as_json: bool,
    output: BinaryIO,
    engines: tuple[str, ...],
) -> None:
    from kakuremino.core.router import AllEnginesFailed, NoRoute, Router
    from kakuremino.core.safety import TargetNotAllowed, TargetUnresolvable
    from kakuremino.schemas import fetch_response

    request = _fetch_request(url, request_json)
    if engines:
        request = request.model_copy(update={"engines": list(engines)})
    try:
        router = Router(load_config(config_path))
        result = asyncio.run(router.fetch(request))
    except (ValueError, TypeError, OSError) as e:
        # Config errors and unknown engines (ValueErrors), unreadable files, bad env values.
        raise CommandError(str(e)) from e
    except (TargetNotAllowed, TargetUnresolvable, NoRoute, AllEnginesFailed) as e:
        raise CommandError(str(e)) from e

    if as_json:
        output.write(fetch_response(result).model_dump_json(indent=2).encode() + b"\n")
    else:
        for attempt in result.attempts:
            outcome = attempt.error or attempt.blocked or "ok"
            via = f" via {attempt.proxy}" if attempt.proxy else ""
            click.echo(
                f"{attempt.engine}{via}: {attempt.status or '-'} {outcome} "
                f"({attempt.elapsed_ms} ms)",
                err=True,
            )
        output.write(result.response.body)
    if result.blocked:
        sys.exit(1)


@cli.command(
    help="Show the configured engines, routes and proxy pools, as GET /api/v1/engines."
)
@config_option
@click.option(
    "--health",
    is_flag=True,
    help="Check each engine instead, as GET /api/v1/engines/health; exit code 1 when one fails.",
)
def engines(config_path: Path | None, health: bool) -> None:
    from kakuremino.core.router import Router
    from kakuremino.schemas import engines_health_response, engines_response

    try:
        config = load_config(config_path)
        router = Router(config)
    except (ValueError, TypeError, OSError) as e:
        raise CommandError(str(e)) from e
    if not health:
        click.echo(engines_response(config, router).model_dump_json(indent=2))
        return
    checks = asyncio.run(router.check_health())
    click.echo(engines_health_response(checks).model_dump_json(indent=2))
    if any(check.healthy is False for check in checks):
        sys.exit(1)


@cli.command(
    help="Try each engine on its own on a URL, plus a few fingerprints the config doesn't have, and "
    "suggest a route for the host. The results go to stderr, the suggested config to stdout; --json "
    "prints the answer of POST /api/v1/probe instead. Exit codes: 0 an engine got through, 1 none "
    "did, 2 error."
)
@click.argument("url")
@config_option
@click.option(
    "--configured-only",
    is_flag=True,
    help="Only the configured engines, not the extra fingerprints.",
)
@click.option(
    "--all",
    "all_engines",
    is_flag=True,
    help="Try browser engines even when another engine got through.",
)
@click.option(
    "--format",
    "fmt",
    type=click.Choice(["toml", "yaml"]),
    help="Format of the suggested config (default: the config file's, else TOML).",
)
@click.option(
    "--json", "as_json", is_flag=True, help="Print the answer of POST /api/v1/probe."
)
def probe(
    url: str,
    config_path: Path | None,
    configured_only: bool,
    all_engines: bool,
    fmt: str | None,
    as_json: bool,
) -> None:
    from pydantic import ValidationError

    from kakuremino.core.router import Router
    from kakuremino.core.safety import TargetNotAllowed, TargetUnresolvable
    from kakuremino.probe import run_probe
    from kakuremino.schemas import ProbeRequest

    if fmt is None:
        yaml_config = config_path is not None and config_path.suffix in (
            ".yaml",
            ".yml",
        )
        fmt = "yaml" if yaml_config else "toml"
    try:
        request = ProbeRequest.model_validate(
            {
                "url": url,
                "configured_only": configured_only,
                "all": all_engines,
                "format": fmt,
            }
        )
    except ValidationError as e:
        raise CommandError(f"invalid request: {_problems(e)}") from e
    try:
        router = Router(load_config(config_path))
        answer = asyncio.run(run_probe(router, request))
    except (ValueError, TypeError, OSError) as e:
        raise CommandError(str(e)) from e
    except (TargetNotAllowed, TargetUnresolvable) as e:
        raise CommandError(str(e)) from e

    if as_json:
        click.echo(answer.model_dump_json(indent=2))
    else:
        _print_probe(answer)
    if not answer.through:
        sys.exit(1)


def _print_probe(answer: "ProbeResponse") -> None:
    rows = [("engine", "status", "result", "time", "page")]
    for r in answer.results:
        rows.append(
            (
                r.engine if r.configured else f"{r.engine} *",
                str(r.status or "-"),
                (
                    "through"
                    if r.through
                    else (r.error or r.blocked or "not through")[:60]
                ),
                f"{r.elapsed_ms:,} ms",
                (
                    ""
                    if r.size is None
                    else f"{r.title or '(no title)'}, {r.size:,} bytes"
                ),
            )
        )
    widths = [max(len(row[i]) for row in rows) for i in range(4)]
    for row in rows:
        cells = [f"{cell:{width}}" for cell, width in zip(row, widths, strict=False)]
        cells[3] = f"{row[3]:>{widths[3]}}"
        click.echo("  ".join([*cells, row[4]]).rstrip(), err=True)
    if not all(r.configured for r in answer.results):
        click.echo("* not in your config", err=True)
    if answer.not_tried:
        click.echo(
            f"Not tried (another engine got through; --all tries them): "
            f"{', '.join(answer.not_tried)}",
            err=True,
        )
    route = answer.route
    if route is not None and route.first_engine_through:
        click.echo(
            f"The route for {', '.join(route.hosts)} already gets through with its first "
            f"engine, {route.chain[0]}: nothing to change.",
            err=True,
        )
    elif answer.suggestion is not None:
        click.echo("\nSuggested route:", err=True)
        click.echo(answer.suggestion, nl=False)
    else:
        click.echo(
            "\nNo engine got through. A browser engine or a proxy pool may help: see "
            "the configuration docs.",
            err=True,
        )
