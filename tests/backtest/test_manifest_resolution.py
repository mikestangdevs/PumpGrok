"""Dataset digest and git code-version resolution. No network."""

from __future__ import annotations

from pathlib import Path

import pytest

from pumpgrok.backtest.manifest import (
    UNKNOWN_DEV,
    _git_dir,
    _read_ref,
    _resolve_dataset_dir,
    dataset_digest,
    default_code_version,
)

_SHA = "a" * 40


def test_dataset_digest_requires_a_directory_of_files(tmp_path: Path) -> None:
    missing = tmp_path / "absent"
    with pytest.raises(FileNotFoundError, match="not found"):
        dataset_digest(missing)
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(ValueError, match="no files"):
        dataset_digest(empty)
    (empty / "events.jsonl").write_bytes(b"{}\n")
    digest = dataset_digest(empty)
    assert len(digest) == 64
    assert dataset_digest(str(empty)) == digest


def test_an_empty_dataset_name_is_refused() -> None:
    with pytest.raises(ValueError, match="non-empty"):
        _resolve_dataset_dir("")


def test_git_dir_follows_a_gitfile_and_stops_on_a_bad_pointer(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    (work / ".git").write_text(f"gitdir: {real}\n", encoding="utf-8")
    assert _git_dir(work / "src" / "file.py") == real

    (work / ".git").write_text("not a gitdir\n", encoding="utf-8")
    assert _git_dir(work) is None

    bare = tmp_path / "bare"
    bare.mkdir()
    assert _git_dir(bare / "file.py") is None


def test_read_ref_uses_a_loose_file_then_packed_refs(tmp_path: Path) -> None:
    gitdir = tmp_path / "git"
    gitdir.mkdir()
    loose = gitdir / "refs" / "heads"
    loose.mkdir(parents=True)
    (loose / "main").write_text(_SHA + "\n", encoding="utf-8")
    assert _read_ref(gitdir, gitdir, "refs/heads/main") == _SHA

    other = tmp_path / "packed"
    other.mkdir()
    packed_sha = "b" * 40
    (other / "packed-refs").write_text(
        f"# pack-refs\n^{packed_sha} peeled\n{packed_sha} refs/heads/topic\n",
        encoding="utf-8",
    )
    assert _read_ref(gitdir, other, "refs/heads/topic") == packed_sha
    assert _read_ref(gitdir, other, "refs/heads/missing") is None


def test_default_code_version_reads_head_or_reports_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gitdir = tmp_path / "git"
    gitdir.mkdir()
    monkeypatch.setattr("pumpgrok.backtest.manifest._git_dir", lambda _start: gitdir)

    (gitdir / "HEAD").write_text(_SHA + "\n", encoding="utf-8")
    assert default_code_version() == _SHA

    (gitdir / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    assert default_code_version() == UNKNOWN_DEV
    heads = gitdir / "refs" / "heads"
    heads.mkdir(parents=True)
    (heads / "main").write_text(_SHA + "\n", encoding="utf-8")
    assert default_code_version() == _SHA

    (gitdir / "commondir").write_text("missing-common\n", encoding="utf-8")
    assert default_code_version() == _SHA
    (gitdir / "commondir").unlink()

    (gitdir / "HEAD").unlink()
    (gitdir / "HEAD").mkdir()
    assert default_code_version() == UNKNOWN_DEV

    monkeypatch.setattr("pumpgrok.backtest.manifest._git_dir", lambda _start: None)
    assert default_code_version() == UNKNOWN_DEV
