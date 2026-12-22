import json
from pathlib import Path

import pytest

from kakuremino.core.detect import detect_block
from kakuremino.core.models import EngineResponse


def response(
    status: int = 200,
    body: bytes = b"<html></html>",
    headers: dict[str, str] | None = None,
) -> EngineResponse:
    return EngineResponse(
        url="https://example.com", status=status, headers=headers or {}, body=body
    )


@pytest.mark.parametrize(
    "resp, reason",
    [
        (response(), None),
        (response(404), None),
        (response(402), "status 402"),
        (response(403), "status 403"),
        (response(429), "status 429"),
        (response(503), "status 503"),
        (response(468), "status 468"),
        (
            response(403, headers={"cf-mitigated": "challenge"}),
            "header cf-mitigated: challenge",
        ),
        (response(body=b"<title>Just a moment...</title>"), "Cloudflare challenge"),
        (response(body=b"window._cf_chl_opt = {}"), "Cloudflare challenge"),
        (response(body=b'<script src="/_sec/cp_challenge/x.js">'), "Akamai challenge"),
        (response(body=b'<div id="sec-if-cpt-container">'), "Akamai challenge"),
        (response(body=b"https://geo.captcha-delivery.com/c"), "DataDome captcha"),
        (
            response(202, headers={"x-amzn-waf-action": "challenge"}),
            "header x-amzn-waf-action: challenge",
        ),
        (
            response(405, headers={"x-amzn-waf-action": "captcha"}),
            "header x-amzn-waf-action: captcha",
        ),
        (
            response(202, body=b"<script>window.AwsWafIntegration.getToken()</script>"),
            "AWS WAF challenge",
        ),
    ],
    ids=[
        "ok",
        "404",
        "402",
        "403",
        "429",
        "503",
        "468",
        "cf-mitigated",
        "cf-title",
        "cf-chl-opt",
        "akamai-cp-challenge",
        "akamai-cpt-container",
        "datadome",
        "aws-waf-challenge",
        "aws-waf-captcha",
        "aws-waf-page",
    ],
)
def test_detect_block(resp: EngineResponse, reason: str | None) -> None:
    assert detect_block(resp) == reason


def test_markers_ignored_outside_html() -> None:
    body = b'{"note": "<title>Just a moment...</title>"}'
    assert (
        detect_block(response(body=body, headers={"content-type": "application/json"}))
        is None
    )


FIXTURES = Path(__file__).parent / "fixtures"


@pytest.mark.parametrize(
    "fixture, status, reason",
    [
        ("incapsula.html", 200, "Imperva Incapsula block"),
        ("safeline.html", 200, "SafeLine WAF challenge"),
        ("safeline.html", 468, "SafeLine WAF challenge"),
        ("tencent-waf.html", 200, "Tencent WAF captcha"),
        ("ozon-antibot.html", 200, "Antibot challenge page"),
    ],
    ids=[
        "incapsula",
        "safeline-browser",
        "safeline-468",
        "tencent-waf",
        "ozon-antibot",
    ],
)
def test_real_block_pages(fixture: str, status: int, reason: str) -> None:
    # Trimmed real responses (2026-12), with IDs, addresses and dates replaced.
    body = (FIXTURES / "blocks" / fixture).read_bytes()
    page = response(status, body, {"content-type": "text/html; charset=utf-8"})

    assert detect_block(page) == reason


@pytest.mark.parametrize(
    "fixture", sorted((FIXTURES / "flaresolverr").glob("*.json")), ids=lambda p: p.stem
)
def test_real_pages_are_not_blocks(fixture: Path) -> None:
    # The FlareSolverr contract fixtures hold real pages; no marker may match them.
    solution = json.loads(fixture.read_text())["body"].get("solution") or {}
    if not isinstance(solution, dict) or not solution.get("response"):
        pytest.skip("no page in this fixture")
    page = response(200, solution["response"].encode(), {"content-type": "text/html"})

    assert detect_block(page) is None
