"""TTY progress line for long-running CLI scans."""

from __future__ import annotations

import sys
from typing import TextIO


def format_bar(done: int, total: int, width: int = 28) -> str:
    if total <= 0:
        frac = 1.0
    else:
        frac = min(max(done / total, 0.0), 1.0)
    filled = int(round(frac * width))
    filled = min(max(filled, 0), width)
    return f"[{'#' * filled}{'-' * (width - filled)}] {frac * 100:5.1f}%"


def format_duration(seconds: float) -> str:
    s = int(max(seconds, 0))
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    if h:
        return f"{h}h{m:02d}m"
    if m:
        return f"{m}m{s:02d}s"
    return f"{s}s"


def emit_progress(line: str, *, stream: TextIO | None = None) -> None:
    """Always print a full line. `\r` bars vanish in many IDE terminals."""
    stream = stream or sys.stdout
    print(line, file=stream, flush=True)


def finish_progress(*, stream: TextIO | None = None) -> None:
    # Newline-based progress already ends each update; keep for callers.
    return
