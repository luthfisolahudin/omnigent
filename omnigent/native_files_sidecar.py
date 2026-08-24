"""Sidecar file relaying a host-spawned native session's watched file paths.

The host prints the ``↑ Runner started`` block the instant it spawns a runner
subprocess — before the inner CLI (e.g. ``claude``) has booted — so the files
that CLI writes and the runner watches are not yet known. For claude-native
those are the transcript JSONL and Claude's ``sessions/<pid>.json`` status file.

The runner resolves both once the CLI boots, but its stdout goes to the runner
log, not the host terminal, and host↔runner have no direct message channel. The
one handle both sides already share is the runner log path (the host opens it and
passes it to the runner via ``OMNIGENT_PROCESS_LOG_FILE``), and in the host-daemon
flow the runner is a local subprocess of the host. So the runner writes the
resolved paths to a small JSON file next to its log, and the host polls for it and
prints. This module owns the path derivation and JSON schema so both sides agree.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from pathlib import Path

NATIVE_FILES_SIDECAR_SUFFIX = ".native-files.json"


def native_files_sidecar_path(runner_log_path: Path) -> Path:
    """Return the sidecar path paired with a runner log file.

    Derived from the runner's log path (the one handle host and runner both
    hold) so neither side has to recompute a directory: e.g.
    ``runner-abc-20260824.log`` → ``runner-abc-20260824.native-files.json``.
    Uses the stem (not :meth:`Path.with_suffix`) so a dotted log name still
    yields a single, predictable sidecar name.

    :param runner_log_path: The runner's captured stdout/stderr log path.
    :returns: The sidecar file path (not guaranteed to exist).
    """
    return runner_log_path.parent / f"{runner_log_path.stem}{NATIVE_FILES_SIDECAR_SUFFIX}"


def write_native_files_sidecar(
    path: Path,
    *,
    session_id: str,
    transcript: str | None,
    status: str | None,
) -> None:
    """Atomically write the watched-file sidecar.

    A ``None`` field means the runner could not resolve that path within its
    window; the reader renders only the fields that are present.

    :param path: Sidecar path from :func:`native_files_sidecar_path`.
    :param session_id: Omnigent session/conversation id, e.g. ``"conv_abc123"``.
    :param transcript: Resolved transcript JSONL path, or ``None``.
    :param status: Resolved ``sessions/<pid>.json`` path, or ``None``.
    :returns: None.
    """
    payload = {"session_id": session_id, "transcript": transcript, "status": status}
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(json.dumps(payload))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    finally:
        if tmp_path is not None:
            with contextlib.suppress(FileNotFoundError):
                tmp_path.unlink()


def read_native_files_sidecar(path: Path) -> dict[str, object] | None:
    """Read the watched-file sidecar, or ``None`` on any failure.

    :param path: Sidecar path from :func:`native_files_sidecar_path`.
    :returns: The parsed object, or ``None`` when the file is missing,
        unreadable, half-written, or not a JSON object (the caller simply
        retries next tick).
    """
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None
