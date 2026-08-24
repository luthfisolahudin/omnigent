"""Tests for the runner-side native-files sidecar writer.

Exercises :func:`_write_native_files_sidecar_when_ready` — the task the runner
starts for a host-spawned claude-native session to resolve Claude's transcript
JSONL + ``sessions/<pid>.json`` and write them to the sidecar the host prints —
plus its cancellation wiring through ``_cancel_auto_forwarder_task``.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from omnigent.native_files_sidecar import native_files_sidecar_path, read_native_files_sidecar
from omnigent.runner.native import orchestration
from omnigent.runner.native.orchestration import (
    _AUTO_NATIVE_FILES_TASKS,
    _cancel_auto_forwarder_task,
    _register_auto_native_files_task,
    _write_native_files_sidecar_when_ready,
)


def _fake_registry(pane_pid: int | None) -> SimpleNamespace:
    """A resource registry whose claude/main terminal reports ``pane_pid``."""
    instance = SimpleNamespace(pane_pid_sync=lambda: pane_pid)
    entry = SimpleNamespace(terminal_name="claude", session_key="main", instance=instance)
    terminal_registry = SimpleNamespace(list_for_conversation=lambda _sid: [entry])
    return SimpleNamespace(terminal_registry=terminal_registry)


def _write_bridge_state(
    bridge_dir: Path, *, transcript: str | None, claude_session_id: str
) -> None:
    """Write the bridge ``state.json`` the transcript/session-id readers consume."""
    bridge_dir.mkdir(parents=True, exist_ok=True)
    state: dict[str, object] = {"claude_session_id": claude_session_id}
    if transcript is not None:
        state["transcript_path"] = transcript
    (bridge_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")


def _write_status_file(config_dir: Path, *, pid: int, session_id: str) -> Path:
    """Write a minimal interactive ``sessions/<pid>.json`` and return its path."""
    sessions = config_dir / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    path = sessions / f"{pid}.json"
    path.write_text(
        json.dumps(
            {
                "pid": pid,
                "sessionId": session_id,
                "kind": "interactive",
                "status": "busy",
                "statusUpdatedAt": 1,
                "updatedAt": 1,
            }
        ),
        encoding="utf-8",
    )
    return path


def _prep_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """Point the runner log env + Claude config dir at ``tmp_path``.

    :returns: ``(runner_log_path, claude_config_dir)``.
    """
    log = tmp_path / "logs" / "runner-abc.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OMNIGENT_PROCESS_LOG_FILE", str(log))
    config_dir = tmp_path / "claude"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config_dir))
    return log, config_dir


async def test_writes_sidecar_when_both_paths_resolve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both paths present → sidecar carries transcript + status."""
    log, config_dir = _prep_env(tmp_path, monkeypatch)
    bridge = tmp_path / "bridge"
    transcript = tmp_path / "projects" / "slug" / "uuid.jsonl"
    _write_bridge_state(bridge, transcript=str(transcript), claude_session_id="sid-1")
    status = _write_status_file(config_dir, pid=4242, session_id="sid-1")

    await _write_native_files_sidecar_when_ready("conv_1", bridge, _fake_registry(4242))

    assert read_native_files_sidecar(native_files_sidecar_path(log)) == {
        "session_id": "conv_1",
        "transcript": str(transcript),
        "status": str(status),
    }


async def test_status_resolves_via_session_id_scan_when_pane_pid_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """pane_pid unavailable → the status file still resolves by session-id scan."""
    log, config_dir = _prep_env(tmp_path, monkeypatch)
    bridge = tmp_path / "bridge"
    transcript = tmp_path / "t.jsonl"
    _write_bridge_state(bridge, transcript=str(transcript), claude_session_id="sid-scan")
    # File named by a pid the registry does not report; only the scan can find it.
    status = _write_status_file(config_dir, pid=777, session_id="sid-scan")

    await _write_native_files_sidecar_when_ready("conv_2", bridge, _fake_registry(None))

    data = read_native_files_sidecar(native_files_sidecar_path(log))
    assert data is not None and data["status"] == str(status)


async def test_writes_partial_sidecar_on_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the transcript resolves before the deadline → partial sidecar (status None)."""
    monkeypatch.setattr(orchestration, "_NATIVE_FILES_RESOLVE_DEADLINE_S", 0.2)
    monkeypatch.setattr(orchestration, "_NATIVE_FILES_POLL_INTERVAL_S", 0.01)
    log, _config_dir = _prep_env(tmp_path, monkeypatch)
    bridge = tmp_path / "bridge"
    transcript = tmp_path / "t.jsonl"
    # Transcript known; no status file ever written, so it never resolves.
    _write_bridge_state(bridge, transcript=str(transcript), claude_session_id="sid-none")

    await _write_native_files_sidecar_when_ready("conv_3", bridge, _fake_registry(None))

    assert read_native_files_sidecar(native_files_sidecar_path(log)) == {
        "session_id": "conv_3",
        "transcript": str(transcript),
        "status": None,
    }


async def test_writes_nothing_when_neither_resolves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Neither path resolves before the deadline → no sidecar (host prints nothing)."""
    monkeypatch.setattr(orchestration, "_NATIVE_FILES_RESOLVE_DEADLINE_S", 0.2)
    monkeypatch.setattr(orchestration, "_NATIVE_FILES_POLL_INTERVAL_S", 0.01)
    log, _config_dir = _prep_env(tmp_path, monkeypatch)
    bridge = tmp_path / "bridge"
    _write_bridge_state(bridge, transcript=None, claude_session_id="sid-empty")

    await _write_native_files_sidecar_when_ready("conv_4", bridge, _fake_registry(None))

    assert not native_files_sidecar_path(log).exists()


async def test_no_sidecar_without_runner_log_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No ``OMNIGENT_PROCESS_LOG_FILE`` → nothing to pair a sidecar with; no-op."""
    monkeypatch.delenv("OMNIGENT_PROCESS_LOG_FILE", raising=False)
    bridge = tmp_path / "bridge"
    _write_bridge_state(bridge, transcript=str(tmp_path / "t.jsonl"), claude_session_id="sid")
    # Must return promptly without raising even though paths would resolve.
    await _write_native_files_sidecar_when_ready("conv_5", bridge, _fake_registry(1))


async def test_cancellation_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancelled writer leaves no sidecar behind."""
    monkeypatch.setattr(orchestration, "_NATIVE_FILES_RESOLVE_DEADLINE_S", 30.0)
    monkeypatch.setattr(orchestration, "_NATIVE_FILES_POLL_INTERVAL_S", 0.01)
    log, _config_dir = _prep_env(tmp_path, monkeypatch)
    bridge = tmp_path / "bridge"
    # Transcript resolves but status never does, so the writer keeps looping.
    _write_bridge_state(bridge, transcript=str(tmp_path / "t.jsonl"), claude_session_id="sid-x")

    task = asyncio.create_task(
        _write_native_files_sidecar_when_ready("conv_6", bridge, _fake_registry(None))
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not native_files_sidecar_path(log).exists()


async def test_cancel_auto_forwarder_task_cancels_native_files_task() -> None:
    """Teardown of a session's forwarder also cancels its native-files writer."""

    async def _sleep_forever() -> None:
        await asyncio.sleep(3600)

    task: asyncio.Task[object] = asyncio.create_task(_sleep_forever())
    _register_auto_native_files_task("conv_teardown", task)
    assert _AUTO_NATIVE_FILES_TASKS.get("conv_teardown") is task

    await _cancel_auto_forwarder_task("conv_teardown")

    assert "conv_teardown" not in _AUTO_NATIVE_FILES_TASKS
    with pytest.raises(asyncio.CancelledError):
        await task
