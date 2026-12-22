import importlib.util
from pathlib import Path
from types import ModuleType

SCRIPT = Path(__file__).parent.parent / "scripts" / "release_notes.py"


def load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("release_notes", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


release_notes = load_script().release_notes


def test_commits_are_grouped_by_type() -> None:
    subjects = [
        "chore: release 1.1.0",
        "feat: remember the engine that got through",
        "fix(proxy): keep the previous proxies",
        "docs: providers checked again",
        "test: close a gap",
        "refactor!: name the close timeout",
        "a subject without a type",
        "",
    ]

    notes = release_notes("1.1.0", "1.0.0", "ToshY/kakuremino", subjects)

    assert notes == (
        "## Features\n\n- remember the engine that got through\n\n"
        "## Fixes\n\n- keep the previous proxies\n\n"
        "## Documentation\n\n- providers checked again\n\n"
        "## Other\n\n- close a gap\n- name the close timeout\n- a subject without a type\n\n"
        "## Image\n\n```shell\ndocker pull ghcr.io/toshy/kakuremino:1.1.0\n```\n\n"
        "**Full changelog:** https://github.com/ToshY/kakuremino/compare/1.0.0...1.1.0\n"
    )


def test_the_first_release_has_no_commit_list() -> None:
    notes = release_notes("1.0.0", "", "ToshY/kakuremino", ["chore: initial commit"])

    assert notes == (
        "First public release.\n\n"
        "## Image\n\n```shell\ndocker pull ghcr.io/toshy/kakuremino:1.0.0\n```\n"
    )


def test_a_release_with_only_its_release_commit_lists_nothing() -> None:
    notes = release_notes(
        "1.0.1", "1.0.0", "ToshY/kakuremino", ["chore: release 1.0.1"]
    )

    assert notes.startswith("## Image")
