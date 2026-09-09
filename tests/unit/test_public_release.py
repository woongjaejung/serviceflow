"""The publication check must reject forbidden content and private ancestry."""

import subprocess
import sys
from pathlib import Path

CHECKER = Path(__file__).parents[2] / "ops/check_public_release.py"


def git(root, *args):
    return subprocess.run(
        ["git", "-c", "user.name=Release Test", "-c", "user.email=test@example.invalid", *args],
        cwd=root,
        check=True,
        capture_output=True,
    )


def test_publication_guard_checks_index_content_and_history(tmp_path):
    git(tmp_path, "init", "-q")
    (tmp_path / "README.md").write_text("Synthetic public project\n")
    git(tmp_path, "add", "README.md")
    good = subprocess.run([sys.executable, str(CHECKER)], cwd=tmp_path, capture_output=True)
    assert good.returncode == 0
    private = tmp_path / "evidence"
    private.mkdir()
    (private / "private.txt").write_text("Do not publish\n")
    git(tmp_path, "add", "evidence/private.txt")
    bad_path = subprocess.run([sys.executable, str(CHECKER)], cwd=tmp_path, capture_output=True)
    assert bad_path.returncode == 1
    assert b"excluded-path" in bad_path.stdout
    git(tmp_path, "commit", "-qm", "Private local ancestor")
    git(tmp_path, "rm", "evidence/private.txt")
    git(tmp_path, "commit", "-qm", "Remove from latest snapshot")
    history = subprocess.run(
        [sys.executable, str(CHECKER), "--history"], cwd=tmp_path, capture_output=True
    )
    assert history.returncode == 1  # Deleting from the latest tree is not enough.
    token = "sk-" + "x" * 40
    (tmp_path / "README.md").write_text(token)
    git(tmp_path, "add", "README.md")
    secret = subprocess.run([sys.executable, str(CHECKER)], cwd=tmp_path, capture_output=True)
    assert secret.returncode == 1
    assert b"provider-key" in secret.stdout
    assert token.encode() not in secret.stdout  # Diagnostics must not disclose the value.
