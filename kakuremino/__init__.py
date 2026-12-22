from importlib.metadata import PackageNotFoundError, version


def _version() -> str:
    try:
        return version("kakuremino")
    except PackageNotFoundError:
        # The dev container runs the source without installing it: read pyproject.toml, the one place
        # the version is set.
        import tomllib
        from pathlib import Path

        pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
        return str(tomllib.loads(pyproject.read_text())["project"]["version"])


__version__ = _version()
