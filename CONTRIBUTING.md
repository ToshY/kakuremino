# Contributing

Thanks for your interest in Kakuremino. Contributions of any size are welcome: a report of a page Kakuremino misjudges, a fix,
a new engine or a docs improvement.

Please also read the [AI usage policy](AI_POLICY.md) and the
[code of conduct](https://github.com/ToshY/.github/blob/main/CODE_OF_CONDUCT.md). Report security issues
privately, as described in the [security policy](.github/SECURITY.md), never in a public issue.

## Reporting a wrong result on a site

Kakuremino has no way past bot protection of its own: it runs engines (curl_cffi, FlareSolverr, TRAWL and
others) and recognises block pages. When no engine gets through a site in `kakuremino probe`, there's nothing
to fix here: [When a site stays blocked](https://toshy.github.io/kakuremino/blocked-sites/) lists what to try,
and an engine's own failure belongs in that engine's project.

Use the "Wrong result on a site" issue form for these cases only:

- a block page counted as a success (the attempts show no block, so the chain stopped there);
- a real page counted as blocked;
- an engine that gets through on its own (called directly), but not through Kakuremino.

Include:

- the URL (a page anyone can open, not one behind a login or paywall);
- the output of `kakuremino probe <url>`, which tries every engine and a few extra browser fingerprints on
  their own;
- the attempts of `kakuremino fetch <url>` through your own routes (the page itself isn't needed), and the
  output of `kakuremino engines` if you changed the engines or routes;
- what shows the problem: the page's title and a few lines of its HTML for a misjudged page, or the direct
  call to the engine and its result;
- the Kakuremino version (`kakuremino --version`), and the kind of connection (residential, VPN, data centre),
  since the result depends on the IP address.

Remove credentials and API keys before posting. Kakuremino is meant for pages you could open in your own browser
(see "Use responsibly" in the README); requests for getting past logins, paywalls or CAPTCHAs are closed.

## Development setup

Everything runs in Docker through [Task](https://taskfile.dev); no local Python environment is needed. See
[Development](https://toshy.github.io/kakuremino/development/) for the details.

```shell
task git:hooks   # install the pre-commit hook
task up          # dev server on http://localhost:8000/api/v1/docs
task contribute  # format, lint, type-check and test
```

`AGENTS.md` describes the project's structure and conventions, for people and coding agents alike.

## Making a change

1. **Open an issue first** for anything larger than a small fix, so we can agree on the approach before you
   spend time on it.
2. **Branch from `main`**, named after the change and its issue: `feature/123-dns-timeout`, `fix/456-redirects`.
3. **Keep changes focused.** One logical change per commit, with a message in the style of the history:
   a type (`feat`, `fix`, `docs`, `test`, `refactor`, `build`, `ci` or `chore`), a colon and what changed, such as
   `fix: redirects to a private address are refused`.
4. **Test it.** New behaviour needs tests, which use the local fake site (`tests/conftest.py`), never real
   sites. Coverage must not drop below the floor in `pyproject.toml`. If you change code that parses outside
   input or a security check (URLs, headers, proxy lists, authentication), also run `task fuzz`, and
   `task mutate` for the security checks: a surviving mutant that changes behaviour needs a test (see
   `AGENTS.md`, "Mutation testing").
5. **Update the docs** in `docs/` when behaviour or settings change (`task docs` builds them), and run
   `task openapi` after changing an endpoint or response model.
6. **Run `task contribute`** (black, ruff, mypy, pytest); `task qa` runs every check CI runs.
7. **Open a pull request** that says why the change is needed and links its issue, with a title in the same
   style as a commit message. Keep the branch up to date with `main` by rebasing, not merging. Clean commits
   are rebased onto `main` as they are; otherwise the pull request is squashed into one commit with its title
   as the message.

The maintainer approves the workflow runs of outside pull requests before CI starts, so checks may wait a
little.

## Adding an engine

An engine type can live in its own package as a plugin, without changes to Kakuremino: see
[Engine plugins](https://toshy.github.io/kakuremino/plugins/). Built-in engines are added only for broadly
useful cases.
