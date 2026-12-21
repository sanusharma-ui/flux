"""Hard safety layer: instant kill-switch, mouse-takeover guard, and action validation."""

from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import math
import threading
import time
from typing import Callable, Iterator, Optional, Tuple

from backend.telemetry import trace


_bound_task: ContextVar[Optional[Tuple[int, str, Optional[float]]]] = ContextVar("flux_bound_task", default=None)


class AbortRequested(RuntimeError):
    """Raised immediately when the user halts FLUX (hotkey, Stop button, or mouse takeover)."""


class SafetyViolation(ValueError):
    """Raised when an action violates hard safety rules or invalid parameters."""


@dataclass(frozen=True)
class ActionRecord:
    timestamp: float
    tool: str
    summary: str
    ok: bool


# Key combinations that should never be fired blindly by an autonomous agent.
BLOCKED_HOTKEYS = {
    frozenset({"ctrl", "alt", "delete"}),
    frozenset({"ctrl", "alt", "del"}),
    frozenset({"win", "l"}),
}


class SafetyGuard:
    """Guards every OS action with an interruptible abort flag and mouse-takeover detection."""

    MOUSE_TAKEOVER_PX = 240

    def __init__(
        self,
        mouse_takeover_enabled: bool = True,
        confirm_sensitive: bool = True,
        cursor_provider: Optional[Callable[[], Tuple[int, int]]] = None,
    ):
        self.abort_event = threading.Event()
        self.mouse_takeover_enabled = mouse_takeover_enabled
        self.confirm_sensitive = confirm_sensitive
        self._cursor_provider = cursor_provider
        self._last_agent_cursor: Optional[Tuple[int, int]] = None
        self._abort_reason: str = ""
        self._generation: int = 0
        self._owner: Optional[str] = None
        self._lock = threading.Lock()
        self.history: deque[ActionRecord] = deque(maxlen=100)

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    @property
    def current_owner(self) -> Optional[str]:
        with self._lock:
            return self._owner

    def has_conflicting_owner(self, owner: str) -> bool:
        with self._lock:
            return self._owner is not None and self._owner != owner

    def acquire_lease(self, owner: str) -> int:
        """Grant revocable single-owner desktop input lease and advance task generation."""
        clean_owner = str(owner or "desktop").strip() or "desktop"
        with self._lock:
            if self._owner is not None and self._owner != clean_owner:
                raise SafetyViolation(f"Desktop input is currently owned by {self._owner!r}.")
            self._generation += 1
            self._owner = clean_owner
            self.abort_event.clear()
            self._abort_reason = ""
            self._last_agent_cursor = None
            return self._generation

    def release_lease(self, owner: str, generation: Optional[int] = None) -> None:
        clean_owner = str(owner or "desktop").strip() or "desktop"
        with self._lock:
            if self._owner == clean_owner and (generation is None or self._generation == generation):
                self._owner = None

    @staticmethod
    def bound_task_info() -> Optional[Tuple[int, str, Optional[float]]]:
        return _bound_task.get()

    @contextmanager
    def bind_task(
        self,
        generation: int,
        *,
        owner: str = "",
        deadline: Optional[float] = None,
    ) -> Iterator[int]:
        token = _bound_task.set((int(generation), str(owner or ""), deadline))
        try:
            yield int(generation)
        finally:
            _bound_task.reset(token)

    def reset(self) -> None:
        """Clear abort flag for new task generations without reviving invalidated generations."""
        with self._lock:
            self.abort_event.clear()
            self._abort_reason = ""
            self._last_agent_cursor = None

    def abort(self, reason: str = "Stopped by user.") -> None:
        """Immediately signal all running OS actions to stop and invalidate the active task generation."""
        with self._lock:
            self._abort_reason = reason
            self._generation += 1
            self._owner = None
            self.abort_event.set()

    @property
    def is_aborted(self) -> bool:
        return self.abort_event.is_set()

    @property
    def abort_reason(self) -> str:
        with self._lock:
            return self._abort_reason or "Stopped by user."

    def check(self) -> None:
        """Raise AbortRequested if aborted, generation invalidated, lease revoked, or mouse taken over."""
        if self.abort_event.is_set():
            raise AbortRequested(self.abort_reason)
        bound = _bound_task.get()
        if bound is not None:
            b_gen, b_owner, b_deadline = bound
            with self._lock:
                cur_gen = self._generation
                cur_owner = self._owner
                reason = self._abort_reason
            if b_gen != cur_gen:
                raise AbortRequested(reason or "Task generation invalidated after Stop.")
            if b_owner and cur_owner is not None and cur_owner != b_owner:
                raise AbortRequested("Desktop input lease revoked.")
            if b_deadline is not None and time.monotonic() > b_deadline:
                raise AbortRequested("Task time budget exceeded.")
        if self.mouse_takeover_enabled and self._cursor_provider and self._last_agent_cursor is not None:
            try:
                cur_x, cur_y = self._cursor_provider()
                exp_x, exp_y = self._last_agent_cursor
                dist = math.hypot(cur_x - exp_x, cur_y - exp_y)
                if dist > self.MOUSE_TAKEOVER_PX:
                    reason = "Mouse takeover detected — you moved the mouse, so FLUX stepped back."
                    trace(
                        "ERROR",
                        "mouse_takeover",
                        f"{reason} ({int(dist)}px > {self.MOUSE_TAKEOVER_PX}px)",
                        level="error",
                        meta={"distance_px": int(dist), "threshold_px": self.MOUSE_TAKEOVER_PX},
                    )
                    self.abort(reason)
                    raise AbortRequested(self.abort_reason)
            except AbortRequested:
                raise
            except Exception:
                pass

    def record_agent_cursor(self, x: int, y: int) -> None:
        """Remember where FLUX intentionally placed the cursor for takeover detection."""
        with self._lock:
            self._last_agent_cursor = (int(x), int(y))

    def clear_agent_cursor(self) -> None:
        with self._lock:
            self._last_agent_cursor = None

    def sleep_interruptible(self, seconds: float) -> None:
        """Sleep up to `seconds`, waking within 50ms if abort is triggered."""
        duration = max(0.0, min(float(seconds), 30.0))
        deadline = time.monotonic() + duration
        while True:
            self.check()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            if self.abort_event.wait(min(0.05, remaining)):
                raise AbortRequested(self.abort_reason)

    @staticmethod
    def validate_norm_coord(value: object, name: str = "coordinate") -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise SafetyViolation(f"{name} must be a number between 0 and 1000.")
        num = float(value)
        if not math.isfinite(num) or num < 0.0 or num > 1000.0:
            raise SafetyViolation(f"{name} must be between 0 and 1000 (got {value!r}).")
        return num

    @staticmethod
    def validate_hotkey(keys: list[str]) -> list[str]:
        if not keys or len(keys) > 4:
            raise SafetyViolation("hotkey requires between 1 and 4 keys.")
        normalized = [str(k).strip().lower() for k in keys if str(k).strip()]
        if len(normalized) != len(keys):
            raise SafetyViolation("hotkey contains an empty key name.")
        if frozenset(normalized) in BLOCKED_HOTKEYS:
            raise SafetyViolation(f"Blocked unsafe key combination: {'+'.join(normalized)}")
        return normalized

    def log_action(self, tool: str, summary: str, ok: bool = True) -> None:
        self.history.append(ActionRecord(time.time(), tool, summary, ok))
