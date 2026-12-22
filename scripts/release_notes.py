"""Release notes from commit subjects, grouped by type: `release.yml` pipes `git log --format=%s` in.

Usage: git log --format=%s <previous>..<tag> | python3 scripts/release_notes.py <tag> <previous> <repo>
(an empty <previous> for the first release). GitHub's own generated notes list merged pull requests only,
and small changes go straight to main.
"""

import re
import sys

GROUPS = {"feat": "Features", "fix": "Fixes", "docs": "Documentation"}
SUBJECT = re.compile(r"^(?P<type>[a-z]+)(?:\([^)]*\))?!?: (?P<text>.+)$")
RELEASE_COMMIT = re.compile(r"^chore: release \d+\.\d+\.\d+$")


def release_notes(tag: str, previous: str, repo: str, subjects: list[str]) -> str:
    parts = []
    if not previous:
        parts.append("First public release.")
    else:
        grouped: dict[str, list[str]] = {}
        for subject in subjects:
            subject = subject.strip()
            if not subject or RELEASE_COMMIT.match(subject):
                continue
            match = SUBJECT.match(subject)
            group = GROUPS.get(match["type"], "Other") if match else "Other"
            grouped.setdefault(group, []).append(match["text"] if match else subject)
        for group in [*GROUPS.values(), "Other"]:
            if group in grouped:
                lines = "\n".join(f"- {text}" for text in grouped[group])
                parts.append(f"## {group}\n\n{lines}")
    parts.append(f"## Image\n\n```shell\ndocker pull ghcr.io/{repo.lower()}:{tag}\n```")
    if previous:
        parts.append(
            f"**Full changelog:** https://github.com/{repo}/compare/{previous}...{tag}"
        )
    return "\n\n".join(parts) + "\n"


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    tag, previous, repo = argv
    sys.stdout.write(release_notes(tag, previous, repo, sys.stdin.read().splitlines()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
