import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ops import recovery


def _record(path: Path) -> dict[str, object]:
    return {
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "bytes": path.stat().st_size,
        "mode": "0600",
    }


def _backup(tmp_path: Path) -> Path:
    directory = tmp_path / "backup"
    directory.mkdir(mode=0o700)
    archive = directory / recovery.ARCHIVE
    shipping = directory / recovery.SHIPPING
    archive.write_bytes(b"postgres-custom-archive-fixture")
    shipping.write_bytes(b"sqlite-fixture")
    manifest = {
        "format": 1,
        "schema_revision": recovery.SCHEMA_REVISION,
        "created_at": datetime.now(UTC).isoformat(),
        "database": "serviceflow_test",
        "schema": "sf_recovery_fixture",
        "files": {recovery.ARCHIVE: _record(archive), recovery.SHIPPING: _record(shipping)},
        "table_counts": {"alembic_version": 1, "outbox_jobs": 1},
    }
    (directory / recovery.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    return directory


def test_manifest_accepts_private_complete_backup(tmp_path):
    directory = _backup(tmp_path)
    assert recovery.validate_manifest(directory)["table_counts"] == {
        "alembic_version": 1,
        "outbox_jobs": 1,
    }


def test_manifest_refuses_tampered_archive(tmp_path):
    directory = _backup(tmp_path)
    (directory / recovery.ARCHIVE).write_bytes(b"changed")
    with pytest.raises(recovery.RecoveryError, match="CHECKSUM_MISMATCH"):
        recovery.validate_manifest(directory)


def test_manifest_refuses_invalid_time_revision_and_count_types(tmp_path):
    directory = _backup(tmp_path)
    manifest_path = directory / recovery.MANIFEST
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["created_at"] = "not-a-time"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(recovery.RecoveryError, match="MANIFEST_INVALID"):
        recovery.validate_manifest(directory)

    manifest["created_at"] = datetime.now(UTC).isoformat()
    manifest["schema_revision"] = "unknown"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(recovery.RecoveryError, match="SCHEMA_REVISION_MISMATCH"):
        recovery.validate_manifest(directory)

    manifest["schema_revision"] = recovery.SCHEMA_REVISION
    manifest["table_counts"]["outbox_jobs"] = True
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(recovery.RecoveryError, match="MANIFEST_INVALID"):
        recovery.validate_manifest(directory)


def test_manifest_refuses_symlinked_shipping_snapshot(tmp_path):
    directory = _backup(tmp_path)
    replacement = tmp_path / "outside.sqlite3"
    replacement.write_bytes(b"outside")
    (directory / recovery.SHIPPING).unlink()
    (directory / recovery.SHIPPING).symlink_to(replacement)
    with pytest.raises(recovery.RecoveryError, match="UNSAFE_BACKUP_PATH|CHECKSUM_MISMATCH"):
        recovery.validate_manifest(directory)


def test_backup_never_overwrites_existing_directory(tmp_path):
    directory = tmp_path / "already-there"
    directory.mkdir()
    with pytest.raises(recovery.RecoveryError, match="OUTPUT_EXISTS"):
        recovery.create_backup(directory, tmp_path / "not-read.sqlite3", quiesced=True)


@pytest.mark.parametrize(
    "target",
    ["serviceflow", "serviceflow_test", "serviceflow_restore_bad", "other_restore_" + "a" * 32],
)
def test_restore_target_must_be_new_generated_database(tmp_path, target):
    directory = _backup(tmp_path)
    with pytest.raises(recovery.RecoveryError, match="UNSAFE_RESTORE_TARGET"):
        recovery.restore_backup(directory, target)


def test_shipping_copy_race_preserves_another_writers_file(tmp_path, monkeypatch):
    directory = _backup(tmp_path)
    target = tmp_path / "restored.sqlite3"

    def competing_writer(*args, **kwargs):
        target.write_bytes(b"other-owned-data")
        raise FileExistsError()

    monkeypatch.setattr(recovery.os, "open", competing_writer)
    with pytest.raises(FileExistsError):
        recovery._copy_shipping_snapshot(directory, target)
    assert target.read_bytes() == b"other-owned-data"


def test_shipping_copy_is_private_from_creation(tmp_path):
    directory = _backup(tmp_path)
    target = tmp_path / "restored.sqlite3"
    recovery._copy_shipping_snapshot(directory, target)
    assert target.stat().st_mode & 0o777 == 0o600
    assert target.read_bytes() == (directory / recovery.SHIPPING).read_bytes()
