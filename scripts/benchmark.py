"""Try real sites with each engine: `task benchmark` (manual only, never in tests or CI).

Each URL from the list (default scripts/sites.txt) is fetched by every curl_cffi engine below on
its own, and by FlareSolverr and Byparr (real browsers) only when all of them fail. A cell shows
the status, `+recipe` when the page holds recipe data (`"@type": "Recipe"`, what recipe managers
such as Mealie need), the block reason, or the error. Results depend on the day and the IP address.
"""

import argparse
import asyncio
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

from kakuremino.config import Config
from kakuremino.core.models import FetchRequest
from kakuremino.core.router import AllEnginesFailed, Router

SITES = Path(__file__).with_name("sites.txt")
# Go's TLS fingerprint on Firefox impersonation: what some Akamai-protected sites need
# (docs/configuration.md, "Sites that need a particular fingerprint").
GO_JA3 = (
    "771,49195-49199-49196-49200-52393-52392-49161-49171-49162-49172-4865-4866-4867,"
    "0-11-65281-23-18-5-10-13-16-43-51,4588-29-23-24-25,0"
)
CURL_ENGINES = {
    "plain": {"type": "curl_cffi"},
    "chrome": {"type": "curl_cffi", "impersonate": "chrome"},
    "firefox": {"type": "curl_cffi", "impersonate": "firefox"},
    "safari": {"type": "curl_cffi", "impersonate": "safari"},
    "firefox_go": {"type": "curl_cffi", "impersonate": "firefox", "ja3": GO_JA3},
    # Some sites let only mobile browsers through (docs/configuration.md).
    "chrome_android": {"type": "curl_cffi", "impersonate": "chrome_android"},
}
RECIPE = re.compile(rb'"@type"\s*:\s*(\[[^\]]*)?"Recipe"')
TITLE = re.compile(rb"<title[^>]*>(.*?)</title>", re.DOTALL | re.IGNORECASE)
WIDTH = 18


def read_sites(path: Path) -> list[tuple[str, str]]:
    sites = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            source, url = line.split()
            sites.append((source, url))
    return sites


def wait_for(url: str, timeout: float = 120) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            with urllib.request.urlopen(url, timeout=5):
                return
        # A solver that's still starting may also accept the connection and not answer in time.
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            if time.monotonic() > deadline:
                raise
            time.sleep(2)


async def try_engine(
    router: Router, url: str, engine: str, timeout: float
) -> tuple[str, bool, str]:
    """(cell text, got through (2xx, not a block), page title and size to check by hand)."""
    try:
        result = await router.fetch(
            FetchRequest.model_validate({"url": url, "timeout": timeout}), [engine]
        )
    except AllEnginesFailed as e:
        return "error: " + (e.attempts[-1].error or ""), False, ""
    except Exception as e:  # noqa: BLE001 - report every failure and go on
        return f"{type(e).__name__}: {e}", False, ""
    attempt, response = result.attempts[-1], result.response
    if attempt.blocked:
        return f"{response.status} {attempt.blocked}", False, ""
    recipe = " +recipe" if RECIPE.search(response.body) else ""
    title = TITLE.search(response.body)
    page = (
        title.group(1).decode(errors="replace").strip()[:60] if title else "(no title)"
    )
    page += f", {len(response.body):,} bytes"
    return f"{response.status}{recipe}", 200 <= response.status < 300, page


async def benchmark(sites: list[tuple[str, str]], solvers: dict[str, str]) -> None:
    engines: dict[str, dict[str, str]] = dict(CURL_ENGINES)
    for name, url in solvers.items():
        engines[name] = {"type": "flaresolverr", "url": url}
    # The route is unused: every fetch names its engine.
    router = Router(
        Config.model_validate(
            {"engines": engines, "routes": [{"hosts": ["*"], "chain": ["plain"]}]}
        )
    )
    print(f"{'source':24} {'host':28} " + " ".join(f"{e:{WIDTH}}" for e in engines))
    passed = 0
    browser_pages: list[str] = []
    for source, url in sites:
        host = url.split("/")[2].removeprefix("www.")
        results = [await try_engine(router, url, e, 30) for e in CURL_ENGINES]
        ok = any(good for _, good, _ in results)
        if not ok:
            for name in solvers:
                cell, good, page = await try_engine(router, url, name, 90)
                results.append((cell, good, page))
                if good:
                    browser_pages.append(f"{host[:28]:28} {name:8} {page}")
            ok = any(good for _, good, _ in results)
        passed += ok
        cells = [cell for cell, _, _ in results]
        print(
            f"{source:24} {host[:28]:28} "
            + " ".join(f"{cell[:WIDTH]:{WIDTH}}" for cell in cells),
            flush=True,
        )
    print(
        f"\n{passed} of {len(sites)} URLs answered 2xx without a block by some engine."
    )
    if browser_pages:
        # A block page the detection doesn't know looks like a success.
        print("\nPages only a browser got, to check by hand (title, size):")
        print("\n".join(browser_pages))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("sites", nargs="?", type=Path, default=SITES)
    parser.add_argument(
        "--solver",
        default="http://flaresolverr:8191",
        help="FlareSolverr URL for URLs every curl engine fails; '' to skip it",
    )
    parser.add_argument(
        "--byparr",
        default="http://byparr:8191",
        help="Byparr URL for URLs every curl engine fails; '' to skip it",
    )
    parser.add_argument("--only", default="", help="only URLs containing this text")
    args = parser.parse_args()
    sites = [(s, u) for s, u in read_sites(args.sites) if args.only in s + " " + u]
    solvers = {
        name: url
        for name, url in (("solver", args.solver), ("byparr", args.byparr))
        if url
    }
    for url in solvers.values():
        wait_for(f"{url}/health")
    asyncio.run(benchmark(sites, solvers))


if __name__ == "__main__":
    main()
