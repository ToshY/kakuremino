# Security policy

## Reporting a vulnerability

Report security issues privately through GitHub's
[private vulnerability reporting](https://github.com/ToshY/kakuremino/security/advisories/new). Don't open a
public issue for them.

Kakuremino has one maintainer. Expect an acknowledgement within 7 days and a status update within 14 days.
Please allow up to 90 days for a fix and coordinated disclosure before publishing details; critical issues are
fixed and disclosed sooner.

## Supported versions

Only the latest release gets security fixes. Update to it before reporting, if you can.

## What counts

Kakuremino fetches URLs on behalf of its clients, so these are vulnerabilities:

- getting past the SSRF guard: reaching private, loopback or link-local addresses without
  `allow_private_targets`, for example through redirects or DNS rebinding;
- using the API, the FlareSolverr API or the forward proxy without a valid API key when keys are configured;
- API keys, proxy credentials or other secrets appearing in logs, errors or responses;
- exposing the forward proxy's CA private key, or certificates the proxy issues being usable elsewhere.

## What doesn't

- A site that still blocks Kakuremino: see [When a site stays blocked](https://toshy.github.io/kakuremino/blocked-sites/).
- Running without API keys on a network others can reach, or with `allow_private_targets: true`: both are
  documented choices.
- Vulnerabilities in a dependency that Kakuremino has already updated past; for one in the current release,
  a report is welcome.
