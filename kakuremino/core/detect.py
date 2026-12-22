from kakuremino.core.models import EngineResponse

# 402 is used by some bot walls (e.g. allrecipes.com, Cloudflare pay-per-crawl); 468 is SafeLine WAF's.
BLOCKED_STATUSES = {401, 402, 403, 429, 468, 503}

# (header, value substring) pairs that only bot protection sets.
BLOCKED_HEADERS = [
    ("cf-mitigated", "challenge"),
    # AWS WAF answers its challenge with status 202, so the status alone doesn't give it away.
    ("x-amzn-waf-action", "challenge"),
    ("x-amzn-waf-action", "captcha"),
]

# Substrings that only appear on challenge pages, even when served with status 200.
CHALLENGE_MARKERS = [
    ("Cloudflare challenge", "<title>Just a moment...</title>"),
    ("Cloudflare challenge", "_cf_chl_opt"),
    ("Akamai challenge", "/_sec/cp_challenge/"),
    ("Akamai challenge", "sec-if-cpt-container"),
    ("DataDome captcha", "geo.captcha-delivery.com"),
    ("PerimeterX captcha", "px-captcha"),
    ("AWS WAF challenge", "AwsWafIntegration"),
    # Imperva's block page, served with status 200.
    ("Imperva Incapsula block", "Incapsula incident ID"),
    # SafeLine serves its challenge's files from /.safeline/ (status 468, or 200 to a browser).
    ("SafeLine WAF challenge", "/.safeline/"),
    # Tencent WAF's captcha page posts to /WafCaptcha; TCaptcha.js alone is also used by login forms.
    ("Tencent WAF captcha", "/WafCaptcha"),
    # ozon.ru's own challenge page (status 403, or 200 to a browser).
    ("Antibot challenge page", "<title>Antibot Challenge Page</title>"),
]

# Challenge pages are small; don't scan multi-megabyte documents.
SCAN_LIMIT = 256 * 1024


def detect_block(response: EngineResponse) -> str | None:
    """The reason the response looks like a block, or None."""
    headers = {k.lower(): v.lower() for k, v in response.headers.items()}

    for name, value in BLOCKED_HEADERS:
        if value in headers.get(name, ""):
            return f"header {name}: {value}"

    content_type = headers.get("content-type", "text/html")
    if "html" in content_type:
        text = response.body[:SCAN_LIMIT].decode("utf-8", errors="ignore")
        for label, marker in CHALLENGE_MARKERS:
            if marker in text:
                return label

    if response.status in BLOCKED_STATUSES:
        return f"status {response.status}"

    return None
