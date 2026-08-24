"""Tests for the host-spawned native-session watched-files sidecar."""

from __future__ import annotations

from pathlib import Path

from omnigent.native_files_sidecar import (
    NATIVE_FILES_SIDECAR_SUFFIX,
    native_files_sidecar_path,
    read_native_files_sidecar,
    write_native_files_sidecar,
)


def test_sidecar_path_derives_from_log_stem() -> None:
    """The sidecar sits next to the runner log, keyed off its stem."""
    log = Path("/var/logs/runner/runner-abc-20260824-162708.log")
    assert native_files_sidecar_path(log) == Path(
        f"/var/logs/runner/runner-abc-20260824-162708{NATIVE_FILES_SIDECAR_SUFFIX}"
    )


def test_sidecar_path_is_dot_safe() -> None:
    """A dotted log name yields one predictable sidecar name (stem, not suffix swap)."""
    log = Path("/logs/runner.v2.log")
    # ``with_suffix`` would produce ``runner.v2.native-files.json`` off the last
    # dot; ``.stem`` drops only the trailing ``.log`` extension.
    assert native_files_sidecar_path(log).name == f"runner.v2{NATIVE_FILES_SIDECAR_SUFFIX}"


def test_write_read_round_trip(tmp_path: Path) -> None:
    """A written sidecar reads back with all fields intact."""
    path = tmp_path / f"runner{NATIVE_FILES_SIDECAR_SUFFIX}"
    write_native_files_sidecar(
        path,
        session_id="conv_abc123",
        transcript="/home/u/.claude/projects/slug/uuid.jsonl",
        status="/home/u/.claude/sessions/4242.json",
    )
    assert read_native_files_sidecar(path) == {
        "session_id": "conv_abc123",
        "transcript": "/home/u/.claude/projects/slug/uuid.jsonl",
        "status": "/home/u/.claude/sessions/4242.json",
    }


def test_write_preserves_none_fields(tmp_path: Path) -> None:
    """A field the runner could not resolve round-trips as ``None``."""
    path = tmp_path / f"runner{NATIVE_FILES_SIDECAR_SUFFIX}"
    write_native_files_sidecar(path, session_id="conv_1", transcript="/a/b.jsonl", status=None)
    data = read_native_files_sidecar(path)
    assert data == {"session_id": "conv_1", "transcript": "/a/b.jsonl", "status": None}


def test_write_is_atomic_replace(tmp_path: Path) -> None:
    """A second write overwrites the first with no stray temp files left behind."""
    path = tmp_path / f"runner{NATIVE_FILES_SIDECAR_SUFFIX}"
    write_native_files_sidecar(path, session_id="conv_1", transcript="/a.jsonl", status="/b.json")
    write_native_files_sidecar(path, session_id="conv_1", transcript="/c.jsonl", status="/d.json")
    assert read_native_files_sidecar(path) == {
        "session_id": "conv_1",
        "transcript": "/c.jsonl",
        "status": "/d.json",
    }
    # No leftover ``.tmp`` scratch files in the directory.
    assert list(tmp_path.iterdir()) == [path]


def test_read_missing_returns_none(tmp_path: Path) -> None:
    """A never-written sidecar reads as ``None`` (the host simply retries)."""
    assert read_native_files_sidecar(tmp_path / "absent.json") is None


def test_read_garbage_returns_none(tmp_path: Path) -> None:
    """A half-written / non-JSON file reads as ``None``."""
    path = tmp_path / "garbage.json"
    path.write_text('{"session_id": "conv_1"', encoding="utf-8")  # truncated
    assert read_native_files_sidecar(path) is None


def test_read_non_object_returns_none(tmp_path: Path) -> None:
    """Valid JSON that is not an object reads as ``None``."""
    path = tmp_path / "list.json"
    path.write_text("[1, 2, 3]", encoding="utf-8")
    assert read_native_files_sidecar(path) is None
