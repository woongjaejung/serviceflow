"""Reject private paths and obvious secret material without printing matched values."""

from __future__ import annotations

import argparse
import re
import subprocess
from pathlib import Path

DOCS = {
    "README.md",
    "docs/ARCHITECTURE.md",
    "docs/LOCAL_SETUP.md",
    "docs/EVALUATION.md",
    "docs/DEMO.md",
    "docs/PUBLICATION.md",
    "docs/assets/login.png",
    "docs/assets/customer-workspace.png",
    "docs/assets/serviceflow-tour.mp4",
    "docs/assets/demo-walkthrough.mp4",
    "docs/assets/demo-walkthrough.gif",
    "docs/assets/workflow.png",
    "ops/RUNBOOK.md",
    "ops/container/README.md",
    "tests/fixtures/multiturn/README.md",
}
ROOT_FILES = {
    ".env.example",
    ".gitignore",
    ".dockerignore",
    ".python-version",
    "pyproject.toml",
    "uv.lock",
    "alembic.ini",
}
PREFIXES = ("src/", "apps/web/", "db/", "evals/", "tests/", "ops/", ".github/")
FORBIDDEN_PARTS = {
    "node_modules",
    ".venv",
    "__pycache__",
    ".local",
    ".worktrees",
    "output",
    "evidence",
    "test-results",
    "playwright-report",
    ".playwright-cli",
    "dist",
}
PATTERNS = {
    "private-key": rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----",
    "provider-key": rb"sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{28,}",
    "github-token": rb"(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{35,})",
    "workstation-path": rb"/Users/[A-Za-z0-9._-]+/",
    "private-home-path": rb"/home/(?!runner/)[A-Za-z0-9._-]+/",
}


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args])


def permitted(name: str) -> bool:
    path = Path(name)
    if set(path.parts) & FORBIDDEN_PARTS:
        return False
    if name in DOCS or name in ROOT_FILES:
        return True
    if path.name.startswith(".env"):
        return False
    if path.suffix in {
        ".md",
        ".log",
        ".png",
        ".mp4",
        ".webm",
        ".zip",
        ".pem",
        ".key",
        ".db",
        ".sqlite",
        ".sqlite3",
        ".dump",
        ".har",
    }:
        return False
    return name.startswith(PREFIXES)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--history", action="store_true", help="Check every tree reachable from HEAD"
    )
    args = parser.parse_args()
    revisions = git("rev-list", "HEAD").decode().splitlines() if args.history else [None]
    violations: list[tuple[str, str]] = []
    checked = 0
    for revision in revisions:
        names = (
            git("ls-tree", "-r", "--name-only", "-z", revision)
            if revision
            else git("ls-files", "-z")
        )
        for raw_name in names.split(b"\0"):
            if not raw_name:
                continue
            name = raw_name.decode()
            checked += 1
            if not permitted(name):
                violations.append((name, "excluded-path"))
                continue
            content = git("show", f"{revision}:{name}") if revision else git("show", f":{name}")
            for rule, pattern in PATTERNS.items():
                if re.search(pattern, content):
                    violations.append((name, rule))
    if not checked:
        raise SystemExit("No tracked files to inspect; stage the intended public files first.")
    for name, rule in sorted(set(violations)):
        print(f"FAIL {name}: {rule}")
    print(f"Checked {checked} file entries; {len(set(violations))} publication violations.")
    return int(bool(violations))


if __name__ == "__main__":
    raise SystemExit(main())
