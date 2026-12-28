"""The photos' part of the nightly backup (scripts/backup-hooks/10-photos)."""

from __future__ import annotations

import os
import subprocess
import tarfile
import time
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[1] / "scripts" / "backup-hooks" / "10-photos"


def _run(step: str, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    # Run by itself, as run-parts does: without its x bit it would be skipped.
    return subprocess.run(
        [HOOK, step],
        env={
            **os.environ,
            "BACKUP_DIR": str(tmp_path / "backups"),
            "PHOTOS_DIR": str(tmp_path / "photos"),
            "BACKUP_KEEP_DAYS": "14",
        },
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture
def kept(tmp_path: Path) -> Path:
    (tmp_path / "photos").mkdir()
    (tmp_path / "photos" / "bag.jpg").write_bytes(b"a bag")
    folder = tmp_path / "backups" / "photos"
    folder.mkdir(parents=True)
    return folder


def test_the_photos_are_kept_and_old_archives_go(tmp_path: Path, kept: Path) -> None:
    for name, days in (("photos-old.tar", 16), ("photos-recent.tar", 3)):
        (kept / name).touch()
        then = time.time() - days * 86400
        os.utime(kept / name, (then, then))
    done = _run("post-backup", tmp_path)
    assert done.returncode == 0, done.stderr
    assert not (kept / "photos-old.tar").exists()
    (kept / "photos-recent.tar").unlink()
    [archive] = kept.iterdir()
    assert archive.stat().st_mode & 0o077 == 0
    with tarfile.open(archive) as photos:
        photo = photos.extractfile("./bag.jpg")
        assert photo is not None
        assert photo.read() == b"a bag"


def test_only_after_the_database(tmp_path: Path, kept: Path) -> None:
    for step in ("pre-backup", "error"):
        assert _run(step, tmp_path).returncode == 0
    assert not list(kept.iterdir())


def test_a_backup_that_failed_says_so(tmp_path: Path, kept: Path) -> None:
    (tmp_path / "photos" / "bag.jpg").unlink()
    (tmp_path / "photos").rmdir()
    assert _run("post-backup", tmp_path).returncode != 0
    assert not list(kept.glob("*.tar"))
