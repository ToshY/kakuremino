from pathlib import Path

from kakuremino.api import openapi_json

COMMITTED = Path(__file__).parent.parent / "docs" / "openapi.json"


def test_committed_openapi_is_current() -> None:
    assert (
        COMMITTED.read_text(encoding="utf-8") == openapi_json()
    ), "docs/openapi.json is out of date: run `task openapi`"
