# Development

Everything runs in Docker through [Task](https://taskfile.dev); no local Python environment is needed.

## Setup

```shell
task git:hooks   # install the pre-commit hook
task up          # dev server with auto-reload on http://localhost:8000/api/v1/docs
task down
```

`task up:sidecars` also starts [FlareSolverr](https://github.com/FlareSolverr/FlareSolverr) and
[ja3proxy](https://github.com/LyleMi/ja3proxy) for trying the external engines. From the dev server they're at
`http://flaresolverr:8191` and `http://ja3proxy:8080`.

The dev server (`task up`, compose service `server`) loads a `.env` file in the repository root, if there is
one (it's git-ignored, and `task gitleaks` skips it): put local settings and secrets such as proxy credentials
there. `.env.example` shows the format. Tests and the QA tools run in the `dev` service, which doesn't load it:
a branch you check out runs its own tests there, and they shouldn't see your secrets. Before running anything
from someone else's pull request, read its changes to `compose.yaml`, `Taskfile.yml`, `.githooks/` and
`tests/conftest.py`.

Run `task` to list all tasks.

### GitHub Codespaces

The repository has a dev container configuration (`.devcontainer/devcontainer.json`): Ubuntu with Task and its
own Docker, so every task works the same in [GitHub Codespaces](https://github.com/features/codespaces) or in
VS Code's "Reopen in Container". Ports 8000 (`task up`) and 8001 (`task docs:live`) are forwarded.

## The image

Releases are published to `ghcr.io/toshy/kakuremino` for amd64 and arm64, tagged with the version (`1.2.3`,
`1.2`, `1`) and `latest`. To build the image yourself:

```shell
docker build --target prod --tag kakuremino .
```

## Quality checks

| Task | What it does |
|---|---|
| `task contribute` | Fix formatting and lint (Black, Ruff), then type-check (Mypy) and test (Pytest). |
| `task qa` | Run every check CI runs, without fixing anything. |
| `task test -- -v` | Run the test suite; extra arguments go to pytest. |
| `task benchmark` | Try the real sites in `scripts/sites.txt` (reported blocked elsewhere) with each engine, and with FlareSolverr and Byparr where they all fail; manual only, never in CI. |
| `task test:cov` | Run the tests with coverage; fails below the floor in `pyproject.toml` (`fail_under`), as CI does. |
| `task fuzz` | The property tests (`tests/test_properties.py`, [Hypothesis](https://hypothesis.readthedocs.io)) with 5,000 generated examples each; `task test` and CI run them with 200 and a fixed seed. They cover the code that parses input Kakuremino doesn't control; run it after changing that code. |
| `task mutate` | Mutation testing with [mutmut](https://github.com/boxed/mutmut): it changes the code in small steps and lists the changes no test notices. Without arguments, the security-relevant functions (about 4 minutes); `task mutate -- "<pattern>"` for others, such as `"kakuremino.core.safety*"`. Manual only; `AGENTS.md` ("Mutation testing") says what to do with a survivor. |
| `task test:e2e` | End-to-end tests of the Docker image (built from source) with a real FlareSolverr; the release workflow runs them too. |
| `task audit` | Audit the runtime dependencies in `uv.lock` (indirect ones included) with pip-audit. |
| `task lock` | Update `uv.lock` after changing dependencies in `pyproject.toml`; `task lock -- --upgrade-package <name>` upgrades one. |
| `task hadolint` | Lint the `Dockerfile`. |
| `task actionlint` / `task zizmor` | Lint and security-audit the GitHub Actions workflows. |
| `task pinact` | Check that GitHub Actions are pinned to commit SHAs (`task pinact:fix` pins them). |
| `task gitleaks` | Scan the working tree for secrets. |
| `task docs` / `task docs:live` | Build the docs, or serve them with live reload on http://localhost:8001. |

## Pre-commit hook

`.githooks/pre-commit` only runs the checks that the staged files affect:

| Staged files | Checks |
|---|---|
| anything | Gitleaks |
| Python, `pyproject.toml`, `uv.lock`, `Dockerfile` | Black, Ruff, Mypy, Pytest |
| `Dockerfile` | Hadolint |
| `.github/` | actionlint, zizmor, pinact |
| `docs/`, `zensical.toml` | Zensical build (strict) |

Skip it once with `git commit --no-verify`.

## Tool versions

Dependencies are managed with uv: `pyproject.toml` lists them (exact pins), `uv.lock` pins every package with hashes. Python tools are in its `dev` dependency group. Every other QA tool is a service in `compose.yaml` under
the `tools` profile, which is the only place its version is defined. Task, the pre-commit hook and CI all run
them with `docker compose run --rm <tool>`, and Dependabot keeps them up to date.
