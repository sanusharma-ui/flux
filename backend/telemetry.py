"""Thread-safe real-time telemetry emitter with automatic API key/token redaction."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from uuid import uuid4
import math
import re
import threading
import time
from typing import Any, Callable, Dict, Optional

VALID_CATEGORIES = frozenset({"VOICE", "AI", "LIVE", "OS", "IPC", "ERROR"})
VALID_LEVELS = frozenset({"info", "ok", "warn", "error"})

# Match known provider key prefixes (including short test tokens), emails, OTPs, and bearer/query secrets.
_SECRET_PATTERNS = (
    re.compile(r"AIza[0-9A-Za-z_\-]{4,}"),
    re.compile(r"gsk_[0-9A-Za-z_\-]{4,}"),
    re.compile(r"nvapi-[0-9A-Za-z_\-]{4,}"),
    re.compile(r"\bsk-[0-9A-Za-z_\-]{12,}"),
    re.compile(r"\b\d{8,12}:[A-Za-z0-9_\-]{25,}\b"),
    re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._\-]{6,}"),
    re.compile(r"(?i)([?&](?:api_)?(?:key|token|code|secret|password|otp)=)[^&\s\"'#]+"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"),
    re.compile(r"\b(?:tok|pat|ghp|gho|xox[baprs])_[A-Za-z0-9_\-]{4,}\b"),
    re.compile(
        r"(?i)\b(password|passwd|pwd|passcode|otp|one[-_\s]?time[-_\s]?(?:code|password)|"
        r"verification[-_\s]?code|pin|cvv|token|secret)\b(\s*(?:is|[:=])\s*)([^\s,;'\"\]\)}]+)"
    ),
    re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"),
)

_SECRET_META_KEY_RE = re.compile(
    r"(api[_-]?key|token|secret|password|passwd|passcode|otp|pin|cvv|email|authorization|bearer)",
    re.IGNORECASE,
)

_sink_lock = threading.Lock()
_trace_sink: Optional[Callable[[Dict[str, Any]], None]] = None


def redact_secrets(text: str) -> str:
    """Strip anything resembling an API key, bearer token, email, password, OTP, or bot token from text."""
    result = str(text)
    if not result:
        return result
    result = _SECRET_PATTERNS[0].sub("[REDACTED]", result)
    result = _SECRET_PATTERNS[1].sub("[REDACTED]", result)
    result = _SECRET_PATTERNS[2].sub("[REDACTED]", result)
    result = _SECRET_PATTERNS[3].sub("[REDACTED]", result)
    result = _SECRET_PATTERNS[4].sub("[REDACTED]", result)
    result = _SECRET_PATTERNS[5].sub(r"\1[REDACTED]", result)
    result = _SECRET_PATTERNS[6].sub(r"\1[REDACTED]", result)
    result = _SECRET_PATTERNS[7].sub("[REDACTED]", result)
    result = _SECRET_PATTERNS[8].sub("[REDACTED]", result)
    result = _SECRET_PATTERNS[9].sub(r"\1\2[REDACTED]", result)
    result = _SECRET_PATTERNS[10].sub("[REDACTED_EMAIL]", result)
    return result


def _sanitize_value(value: Any, *, depth: int = 0) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, str):
        return redact_secrets(value)
    if depth >= 3:
        return redact_secrets(str(value))
    if isinstance(value, (list, tuple)):
        return [_sanitize_value(item, depth=depth + 1) for item in value[:20]]
    if isinstance(value, dict):
        return _sanitize_meta(value, depth=depth + 1)
    return redact_secrets(str(value))


def _sanitize_meta(meta: Optional[Dict[str, Any]], *, depth: int = 0) -> Dict[str, Any]:
    if not isinstance(meta, dict):
        return {}
    cleaned: Dict[str, Any] = {}
    for raw_key, raw_val in list(meta.items())[:24]:
        key = redact_secrets(str(raw_key))
        if _SECRET_META_KEY_RE.search(key):
            cleaned[key] = "[REDACTED]"
        else:
            cleaned[key] = _sanitize_value(raw_val, depth=depth)
    return cleaned


def set_trace_sink(fn: Optional[Callable[[Dict[str, Any]], None]]) -> None:
    """Register (or clear with None) the global callback receiving trace event dicts."""
    global _trace_sink
    with _sink_lock:
        _trace_sink = fn


def get_trace_sink() -> Optional[Callable[[Dict[str, Any]], None]]:
    """Return the currently registered trace sink callback, if any."""
    with _sink_lock:
        return _trace_sink


_attempt = ContextVar("flux_attempt", default=None)


@contextmanager
def trace_attempt():
    """Correlate a Vision or Live call and its worker-thread OS traces, including failures."""
    attempt_id = uuid4().hex[:16]
    token = _attempt.set(attempt_id)
    try:
        yield attempt_id
    finally:
        _attempt.reset(token)


def trace(
    category: str,
    stage: str,
    detail: str,
    *,
    level: str = "info",
    meta: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Emit a structured, secret-redacted telemetry event. Thread-safe; never raises."""
    try:
        lvl = str(level or "info").strip().lower()
        if lvl not in VALID_LEVELS:
            lvl = "info"

        cat = str(category or "IPC").strip().upper()
        if cat not in VALID_CATEGORIES:
            cat = "ERROR" if lvl == "error" else "IPC"

        if _attempt.get():
            meta = {"attempt_id": _attempt.get(), **(meta or {})}
        event: Dict[str, Any] = {
            "type": "trace",
            "category": cat,
            "level": lvl,
            "stage": redact_secrets(str(stage or "event")).strip()[:80],
            "detail": redact_secrets(str(detail or "")).strip(),
            "meta": _sanitize_meta(meta),
            "ts": int(time.time() * 1000),
        }

        with _sink_lock:
            sink = _trace_sink

        if sink is not None:
            try:
                sink(event)
            except Exception:
                pass
        return event
    except Exception:
        return None
