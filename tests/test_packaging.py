import tomllib
from pathlib import Path

import pytest

import kakuremino

PYPROJECT = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())


def test_locked_build_backend_matches_build_system() -> None:
    # The image builds with the "build" group (locked, with hashes) instead of build-system.requires:
    # if the two drift apart, local builds and the image use different backends.
    assert (
        PYPROJECT["dependency-groups"]["build"] == PYPROJECT["build-system"]["requires"]
    )


def test_the_version_is_the_one_in_pyproject() -> None:
    assert kakuremino.__version__ == PYPROJECT["project"]["version"]


def test_an_installed_package_reports_its_own_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(kakuremino, "version", lambda name: "9.8.7")
    assert kakuremino._version() == "9.8.7"
