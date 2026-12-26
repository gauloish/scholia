"""Validate commit messages against Scholia's Conventional Commits rules.

Used both by the local ``commit-msg`` pre-commit hook and by the GitHub Actions
``pr-governance`` CI job to guarantee atomic, SemVer-compatible commit history.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ALLOWED_TYPES = (
    "feat",
    "fix",
    "docs",
    "style",
    "refactor",
    "perf",
    "test",
    "build",
    "ci",
    "chore",
    "revert",
)
MAX_SUBJECT_LENGTH = 72

CONVENTIONAL_SUBJECT_RE = re.compile(
    rf"^(?P<type>{'|'.join(ALLOWED_TYPES)})"
    r"(?:\((?P<scope>[a-z0-9]+(?:-[a-z0-9]+)*)\))?"
    r"(?P<breaking>!)?: "
    r"(?P<description>[a-z0-9].*)$"
)
MERGE_COMMIT_RE = re.compile(r"^Merge (branch|pull request|remote-tracking branch) ")
REVERT_COMMIT_RE = re.compile(r'^Revert ".+"$')


def validate_subject(subject: str, *, allow_merge: bool = False) -> list[str]:
    """Validate a single Git commit subject line against Conventional Commits rules.

    Args:
        subject (str): First line of the commit message without trailing newline.
        allow_merge (bool, optional): Whether GitHub/Git merge commits should be permitted.
            Defaults to ``False``.

    Returns:
        list[str]: Validation error messages; empty list when the subject is valid.
    """
    cleaned = subject.strip()
    if not cleaned:
        return ["Commit subject line cannot be empty."]

    if allow_merge and MERGE_COMMIT_RE.match(cleaned):
        return []

    if REVERT_COMMIT_RE.match(cleaned):
        return []

    errors: list[str] = []
    if len(cleaned) > MAX_SUBJECT_LENGTH:
        errors.append(
            f"Subject exceeds {MAX_SUBJECT_LENGTH} characters ({len(cleaned)} chars): {cleaned!r}"
        )

    if cleaned.endswith("."):
        errors.append(f"Subject must not end with a trailing period: {cleaned!r}")

    match = CONVENTIONAL_SUBJECT_RE.match(cleaned)
    if match is None:
        allowed = ", ".join(ALLOWED_TYPES)
        errors.append(
            "Subject must follow '<type>(<scope>): <lowercase imperative summary>' "
            f"with type in [{allowed}] and lowercase kebab-case scope: {cleaned!r}"
        )

    return errors


def read_commit_subject_from_file(path: Path) -> str:
    """Extract the first non-comment line from a Git commit message file.

    Args:
        path (Path): Path to the commit message file (such as ``.git/COMMIT_EDITMSG``).

    Returns:
        str: First meaningful commit subject line, or an empty string if none exists.
    """
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("#"):
            continue
        return line.strip()
    return ""


def get_commit_subjects_in_range(git_range: str) -> list[tuple[str, str]]:
    """Retrieve commit SHAs and subject lines for a Git revision range.

    Args:
        git_range (str): Git revision range expression (for example ``origin/main..HEAD``).

    Returns:
        list[tuple[str, str]]: Ordered pairs of ``(short_sha, subject)``.

    Raises:
        RuntimeError: If invoking ``git log`` returns a non-zero exit code.
    """
    result = subprocess.run(
        ["git", "log", "--format=%h%x00%s", git_range],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"git log failed for range {git_range!r}: {result.stderr.strip()}")

    commits: list[tuple[str, str]] = []
    for raw_line in result.stdout.splitlines():
        if not raw_line:
            continue
        sha, subject = raw_line.split("\x00", maxsplit=1)
        commits.append((sha, subject))
    return commits


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint supporting commit-file mode and Git-range mode.

    Args:
        argv (list[str] | None, optional): Argument list override for testing.
            Defaults to ``None`` (uses ``sys.argv[1:]``).

    Returns:
        int: Process exit code (``0`` on success, ``1`` on validation failure).
    """
    parser = argparse.ArgumentParser(
        description="Validate Conventional Commits subject lines for Scholia."
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--file",
        type=Path,
        help="Path to a commit message file (used by the commit-msg pre-commit hook).",
    )
    group.add_argument(
        "--range",
        dest="git_range",
        type=str,
        help="Git revision range to validate (for example 'base..head').",
    )
    group.add_argument(
        "--subject",
        type=str,
        help="Direct commit subject string to validate.",
    )
    parser.add_argument(
        "--allow-merge",
        action="store_true",
        help="Allow standard Git merge commit subjects in range validation.",
    )

    args = parser.parse_args(argv)
    failures: list[str] = []

    if args.file is not None:
        subject = read_commit_subject_from_file(args.file)
        failures.extend(validate_subject(subject, allow_merge=args.allow_merge))
    elif args.subject is not None:
        failures.extend(validate_subject(args.subject, allow_merge=args.allow_merge))
    else:
        for sha, subject in get_commit_subjects_in_range(args.git_range):
            for error in validate_subject(subject, allow_merge=args.allow_merge):
                failures.append(f"[{sha}] {error}")

    if failures:
        for failure in failures:
            print(f"ERROR: {failure}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
