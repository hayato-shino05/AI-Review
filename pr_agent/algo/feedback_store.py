"""Tolerant JSONL helpers for the ``repo_memory/<repo>/feedback.jsonl`` stores.

The file is append-only and consumed by several readers
(``rust_accel._get_active_suppressions``, ``servers/review_upgrade``). Two
failure modes are handled here so every consumer can share them:

* unbounded growth — ``append_jsonl`` rotates the file once it exceeds
  ``MAX_FILE_BYTES``, keeping only the newest ``KEEP_TAIL_BYTES`` (rewritten
  atomically via temp file + ``os.replace``);
* fragile reads — ``iter_jsonl`` parses each line independently and skips
  blank or corrupt lines instead of aborting the whole file on the first
  bad record.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections import deque
from pathlib import Path
from typing import Any, Iterator

MAX_FILE_BYTES = 1024 * 1024  # ~1MB
KEEP_TAIL_BYTES = 512 * 1024  # ~512KB


def _rotate_tail(path: Path) -> None:
    """Keep only the newest complete lines, atomically replacing the file."""
    data = path.read_bytes()
    keep = data[-KEEP_TAIL_BYTES:]
    # Drop the first (possibly partial) line of the tail window.
    newline = keep.find(b"\n")
    if newline >= 0:
        keep = keep[newline + 1:]
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=path.name + ".", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "wb") as tmp:
            tmp.write(keep)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def append_jsonl(path: Path, obj: Any) -> None:
    """Append one JSON object as a line, rotating first when over the size cap."""
    line = json.dumps(obj, ensure_ascii=False) + "\n"
    try:
        if path.exists() and path.stat().st_size > MAX_FILE_BYTES:
            _rotate_tail(path)
    except OSError:
        pass  # rotation is best-effort; the append must still happen
    with open(path, "a", encoding="utf-8") as f:
        f.write(line)


def iter_jsonl(path: Path, max_lines: int | None = None) -> Iterator[dict]:
    """Yield parsed JSON objects, skipping blank lines and corrupt records.

    ``max_lines`` keeps only the tail of the file (most recent entries),
    matching the previous ``deque(f, maxlen=...)`` read pattern.
    """
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines: Any = deque(f, maxlen=max_lines) if max_lines else f
            for line in lines:
                line = line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                except (ValueError, TypeError):
                    continue
                if isinstance(data, dict):
                    yield data
    except OSError:
        return
