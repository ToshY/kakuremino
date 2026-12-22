# AI usage policy

Kakuremino is maintained by one person, who reads and reviews every issue and pull request. Submitting
unreviewed AI output shifts that review onto the maintainer. This policy addresses that problem, not AI tools
themselves.

## The rules

- **Disclose all AI use.** If an AI tool wrote, generated or substantially shaped any part of your contribution,
  say so in the pull request, in the format below. There are no exceptions and no minimum.
- **Understand every line you submit.** You must be able to explain what a change does, why it is built that
  way and how it fits the rest of Kakuremino, without asking the tool. "The AI wrote it" is not an answer in a
  review.
- **Run it.** `task contribute` must pass, and a change in behaviour must have been tried, not only generated.
- **Tests must test real behaviour.** Tests run against the local fake site in `tests/conftest.py`; a test that
  mocks away the code under test, or that would still pass if that code were broken, is rejected.
- **Issues need a human too.** AI can help write an issue, but you must review and trim it before posting: no
  padding, no guessed causes, no invented output. A "wrong result" report needs the real output of
  `kakuremino probe` and `kakuremino fetch`, not a description of it.
- **No AI-generated media.** Images, icons and other non-text assets must be made by a person or properly
  licensed.

## Disclosure format

Put this in the pull request description whenever an AI tool was used:

```text
AI tools used: <tool, e.g. Claude Code, Copilot, Cursor>
Extent: <what it did, e.g. "wrote the first version of the parser and its tests; I rewrote the error handling">
```

A short, accurate note is better than a vague one.

## Consequences

Pull requests with undisclosed AI use, or that are clearly unreviewed AI output, are closed with a short note
and without detailed feedback. You are welcome to submit again once the work is reviewed, tested and disclosed.

## Watch out for these

Kakuremino's job is to fetch URLs it is given, so some mistakes are security bugs, not style issues. AI tools
make these mistakes often; write and check this code yourself.

- **The SSRF guard.** Every connection, and every redirect hop, must go through `check_target` before
  connecting, and must connect to the address that was checked (curl's `RESOLVE`, against DNS rebinding).
  Generated code likes to add `follow_redirects=True` or a second request that skips the check.
- **Secrets in logs and errors.** Never log request or response bodies, credentials or raw paths (the
  FlareSolverr path can hold an API key). Use `proxy_label()` for proxy URLs, `SecretStr` for secrets, and
  `extra=fields(...)` for log data.
- **The plugin API.** `EngineConfigBase`, `EngineType`, `EngineError`, `EngineResponse`, `FetchRequest` and
  `check_target` are used by plugins: change them only compatibly.
- **FlareSolverr compatibility.** The FlareSolverr-compatible API is pinned by contract tests against real
  FlareSolverr responses in `tests/fixtures/flaresolverr/`. Never change a fixture to make a test pass.
- **Library APIs that don't exist.** Check curl_cffi impersonation targets and `CurlOpt` options against the
  pinned version, not against what the tool remembers.
- **Real sites in tests.** Tests and CI never contact third-party sites; the manual `task benchmark` is the
  only place for that. Block detection (`core/detect.py`) is based on real responses, not on guesses.
- **New dependencies.** Prefer a small manual implementation; a new dependency needs a reason.

Agents should read `AGENTS.md` first: it describes the project's structure and conventions.

## Maintainers

These rules apply to outside contributions. The maintainer uses AI tools at their own discretion.

## AI is welcome here

This is not an anti-AI policy: much of Kakuremino was written with AI assistance. The problem is work that the
contributor has not run, does not understand and cannot stand behind, whoever or whatever wrote it.

---

_Based on [Ghostty's AI policy](https://github.com/ghostty-org/ghostty/blob/main/AI_POLICY.md) and
[BookOrbit's](https://github.com/bookorbit/bookorbit/blob/main/docs/AI_POLICY.md)._
