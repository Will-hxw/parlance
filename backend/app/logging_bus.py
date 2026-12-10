"""In-memory ring buffer diagnostic log bus with automatic secret redaction."""

from __future__ import annotations

import logging
import re
from collections import deque
from datetime import datetime, timezone
from threading import Lock
from typing import Any

_SECRET_PATTERNS = [
    re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]{10,}", re.IGNORECASE),
    re.compile(r"(sk-[A-Za-z0-9_\-]{6})[A-Za-z0-9_\-]{6,}"),
    re.compile(r"(snx_proj_[A-Za-z0-9_\-]{6})[A-Za-z0-9._\-]{8,}"),
    re.compile(r"(AIza[A-Za-z0-9_\-]{6})[A-Za-z0-9_\-]{10,}"),
    re.compile(r'("api_key"\s*:\s*")[^"]{8,}(")'),
]


def redact_secrets(text: str) -> str:
    out = text
    for pat in _SECRET_PATTERNS:
        if pat.groups == 2:
            out = pat.sub(r"\1****\2", out)
        else:
            out = pat.sub(r"\1****", out)
    return out


class DiagnosticLogBus:
    def __init__(self, maxlen: int = 500) -> None:
        self._buf: deque[dict[str, Any]] = deque(maxlen=maxlen)
        self._lock = Lock()
        self._seq = 0

    def emit(
        self,
        level: str,
        category: str,
        message: str,
        detail: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        entry = {
            "seq": 0,
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": level.upper(),
            "category": category,
            "message": redact_secrets(str(message)),
            "detail": detail or {},
        }
        with self._lock:
            self._seq += 1
            entry["seq"] = self._seq
            self._buf.append(entry)
        return entry

    def recent(self, limit: int = 200, level: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._buf)
        if level:
            lv = level.upper()
            items = [i for i in items if i["level"] == lv]
        return items[-limit:]

    def clear(self) -> None:
        with self._lock:
            self._buf.clear()


log_bus = DiagnosticLogBus()


class _BusLoggingHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            log_bus.emit(record.levelname, record.name, msg)
        except Exception:
            pass


class RedactSecretsFilter(logging.Filter):
    """Sanitize any leaked API keys before writing to console or rotating log files."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            redacted = redact_secrets(rendered)
            if redacted != rendered:
                record.msg = redacted
                record.args = ()
        except Exception:
            pass
        return True


def setup_logging() -> None:
    root = logging.getLogger("meeting_ai")
    if root.handlers:
        return
    root.setLevel(logging.INFO)
    redact_filter = RedactSecretsFilter()
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    # Avoid double-writing to parlance.log when desktop_entry already attaches a RotatingFileHandler on root
    if not logging.getLogger().handlers:
        stream = logging.StreamHandler()
        stream.setFormatter(fmt)
        stream.addFilter(redact_filter)
        root.addHandler(stream)
    else:
        for h in logging.getLogger().handlers:
            h.addFilter(redact_filter)

    bus_handler = _BusLoggingHandler()
    bus_handler.setFormatter(logging.Formatter("%(message)s"))
    root.addHandler(bus_handler)
