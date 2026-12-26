"""Bounded task state machine, sanitized action ledger, and cause-based recovery for FLUX."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
import time
from typing import Dict, List, Optional, Set, Tuple
from uuid import uuid4

from backend.telemetry import redact_secrets, trace


VALID_TASK_STATES = frozenset({
    "observe",
    "plan",
    "execute",
    "verify",
    "recover",
    "needs_user",
    "verified",
    "unknown",
    "failed",
    "blocked",
    "cancelled",
})
TERMINAL_TASK_STATES = frozenset({"verified", "unknown", "failed", "blocked", "cancelled"})

_EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
_OTP_OR_DIGITS_RE = re.compile(r"\b\d{5,}\b")
_QUERY_STRING_RE = re.compile(r"(https?://[^\s?#]+)\?[^\s#]+", re.IGNORECASE)
_INLINE_CRED_RE = re.compile(
    r"(?i)\b(password|passwd|pwd|otp|pin|cvv|token|secret|code)\s*[:=]\s*\S+"
)

_READONLY_RECONCILE_TOOLS = frozenset({
    "list_windows",
    "find_ui_elements",
    "wait",
    "zoom_region",
    "ask_user",
    "highlight_screen",
    "clear_highlights",
})


def sanitize_task_text(text: str, max_len: int = 200) -> str:
    """Scrub API keys, emails, OTPs, query strings, and inline secrets from task state records."""
    cleaned = redact_secrets(str(text or ""))
    cleaned = _QUERY_STRING_RE.sub(r"\1?<redacted>", cleaned)
    cleaned = _INLINE_CRED_RE.sub(r"\1=[REDACTED]", cleaned)
    cleaned = _EMAIL_RE.sub("<email>", cleaned)
    cleaned = _OTP_OR_DIGITS_RE.sub("<digits>", cleaned)
    cleaned = " ".join(cleaned.split())
    return cleaned[:max_len]


def infer_expected_end_state(goal: str) -> str:
    """Name the expected completion check before acting."""
    low = " ".join(str(goal or "").casefold().split())
    if re.search(r"\b(?:create (?:an? |my )?account|register|sign\s*up|account\s+banao)\b", low):
        return "registration_confirmed"
    if re.search(r"\b(?:dark\s+mode|light\s+mode|dark\s+theme|light\s+theme)\b", low):
        return "setting_verified"
    if low.startswith("focus window "):
        return "window_focus"
    if low in {"scroll up", "scroll down"}:
        return "scroll_motion"
    if re.search(r"\b(?:pdf\s+export|export.*pdf|save\s+as\s+pdf)\b", low):
        return "file_exported"
    if re.search(r"^\s*(?:what|why|which|where|how|who|describe|explain|inspect|read|identify|show me)\b|\b(?:kya|kaun|konsa|kaisa|batao|samjhao)\b", low):
        return "inspection_reply"
    return "visual_ui_goal"


@dataclass
class OutstandingAction:
    tool: str
    operation: str
    created_at: float
    needs_reconciliation: bool = True


@dataclass
class TaskState:
    """Explicit task state surviving failed actions, provider failovers, and user follow-ups."""

    task_id: str
    goal_summary: str
    expected_end_state: str
    owner: str
    generation: int
    state: str = "observe"
    remaining_steps: int = 16
    deadline: float = field(default_factory=lambda: time.monotonic() + 90.0)
    completed_steps: List[str] = field(default_factory=list)
    outstanding_actions: List[OutstandingAction] = field(default_factory=list)
    replanning_enabled: bool = True
    last_recovery_cause: str = ""
    force_alternate_observation: bool = False
    pending_confirmation: Optional[Tuple[str, str]] = None
    confirmed_risky: Optional[Tuple[str, str]] = None
    _failure_counts: Dict[Tuple[str, str, Tuple[object, ...]], int] = field(default_factory=dict, repr=False)
    _blocked_strategies: Set[Tuple[str, str, Tuple[object, ...]]] = field(default_factory=set, repr=False)

    @classmethod
    def start(
        cls,
        goal: str,
        *,
        owner: str = "desktop",
        generation: int = 0,
        max_steps: int = 16,
        max_duration_s: float = 90.0,
    ) -> "TaskState":
        return cls(
            task_id=uuid4().hex[:12],
            goal_summary=sanitize_task_text(goal, max_len=160),
            expected_end_state=infer_expected_end_state(goal),
            owner=str(owner or "desktop"),
            generation=int(generation),
            state="observe",
            remaining_steps=max(1, int(max_steps)),
            deadline=time.monotonic() + max(1.0, float(max_duration_s)),
        )

    def transition(self, next_state: str) -> None:
        if next_state not in VALID_TASK_STATES:
            raise ValueError(f"Invalid task state: {next_state!r}")
        self.state = next_state

    @property
    def is_terminal(self) -> bool:
        return self.state in TERMINAL_TASK_STATES

    @property
    def needs_reconciliation(self) -> bool:
        return any(item.needs_reconciliation for item in self.outstanding_actions)

    def remaining_time_s(self) -> float:
        return max(0.0, self.deadline - time.monotonic())

    def budget_exhausted(self) -> bool:
        return self.remaining_steps <= 0 or time.monotonic() > self.deadline

    def consume_step(self) -> None:
        self.remaining_steps = max(0, self.remaining_steps - 1)

    def record_completed_step(self, tool: str, summary: str) -> None:
        clean = sanitize_task_text(f"{tool}: {summary}", max_len=160)
        self.completed_steps.append(clean)
        if len(self.completed_steps) > 20:
            self.completed_steps = self.completed_steps[-20:]
        self.last_recovery_cause = ""
        self.force_alternate_observation = False

    def record_outstanding(self, tool: str, operation: str, *, needs_reconciliation: bool = True) -> None:
        clean_op = sanitize_task_text(operation, max_len=60)
        self.outstanding_actions.append(
            OutstandingAction(
                tool=str(tool),
                operation=clean_op,
                created_at=time.monotonic(),
                needs_reconciliation=needs_reconciliation,
            )
        )

    def resolve_outstanding(self, tool: Optional[str] = None) -> None:
        if tool is None:
            self.outstanding_actions.clear()
        else:
            self.outstanding_actions = [a for a in self.outstanding_actions if a.tool != tool]

    def allows_call_during_reconciliation(self, tool_name: str, args: Dict[str, object]) -> bool:
        if not self.needs_reconciliation:
            return True
        if tool_name in _READONLY_RECONCILE_TOOLS:
            return True
        if tool_name == "browser_control" and str(args.get("operation") or "") == "inspect":
            return True
        if tool_name == "setting_control" and str(args.get("operation") or "") == "read":
            return True
        if tool_name == "windows_settings" and str(args.get("operation") or "") in {"categories", "search", "explain", "read"}:
            return True
        return False

    @staticmethod
    def target_signature(tool_name: str, args: Dict[str, object]) -> str:
        if "id" in args:
            return f"id={args.get('id')}"
        if "query" in args:
            return f"q={sanitize_task_text(str(args.get('query') or ''), 48).casefold()}"
        if "x" in args and "y" in args:
            return f"xy={args.get('x')},{args.get('y')}"
        if "operation" in args:
            return f"op={args.get('operation')}"
        return tool_name

    def is_strategy_blocked(self, tool: str, target_sig: str, obs_sig: Tuple[object, ...]) -> bool:
        return (tool, target_sig, obs_sig) in self._blocked_strategies

    def reset_failure_counts(self) -> None:
        self._failure_counts.clear()
        self._blocked_strategies.clear()
        self.replanning_enabled = True

    def record_failure(
        self,
        *,
        tool: str,
        target: str,
        error: str,
        obs_sig: Tuple[object, ...],
        dialog_visible: bool = False,
    ) -> str:
        key = (str(tool), sanitize_task_text(target, 64), obs_sig)
        count = self._failure_counts.get(key, 0) + 1
        self._failure_counts[key] = count

        low = str(error or "").casefold()
        if count >= 2:
            cause = "repeated_failure"
            self._blocked_strategies.add(key)
            self.replanning_enabled = False
        elif dialog_visible or any(tok in low for tok in ("dialog", "popup", "covered", "occluded")):
            cause = "overlay"
            self.force_alternate_observation = True
        elif any(tok in low for tok in ("loading", "pending", "still loading")):
            cause = "transient_wait"
        elif any(tok in low for tok in ("not in the latest", "not found", "no unambiguous", "missing", "no longer visible")):
            cause = "missing_target"
            self.force_alternate_observation = True
        elif "focus" in low:
            cause = "focus_lost"
        else:
            cause = "action_rejected"

        self.last_recovery_cause = cause
        self.transition("recover")
        trace(
            "AI",
            "task_recover",
            f"Recovery triggered ({cause}) on {tool}",
            level="warn",
            meta={
                "task_id": self.task_id,
                "cause": cause,
                "tool": tool,
                "replanning_enabled": self.replanning_enabled,
                "remaining_steps": self.remaining_steps,
            },
        )
        return cause

    def recovery_prompt_hint(self) -> str:
        parts: List[str] = [
            f"Task ledger [{self.task_id}] | expected_check={self.expected_end_state} | "
            f"remaining_steps={self.remaining_steps} | replanning={'on' if self.replanning_enabled else 'single_step_fallback'}"
        ]
        if self.completed_steps:
            recent = "; ".join(self.completed_steps[-5:])
            parts.append(f"Verified/delivered progress carried across steps: {recent}")
        if self.needs_reconciliation:
            pending_desc = ", ".join(f"{a.tool}({a.operation})" for a in self.outstanding_actions)
            parts.append(
                f"CRITICAL RECONCILIATION REQUIRED: An earlier consequential action [{pending_desc}] had an "
                "unconfirmed outcome (e.g. provider timeout). Perform ONLY read-only reconciliation "
                "(browser_control inspect, find_ui_elements, or visual inspection) before any mutation. "
                "Do NOT resubmit or click submit again."
            )
        if self.last_recovery_cause == "missing_target":
            parts.append(
                "RECOVERY (missing_target): Observation switched to alternate OCR/rescan mode. "
                "Check newly surfaced badges or call find_ui_elements/zoom_region instead of repeating old IDs."
            )
        elif self.last_recovery_cause == "overlay":
            parts.append(
                "RECOVERY (overlay): A modal or overlay blocks the target. Inspect and handle the active dialog first."
            )
        elif self.last_recovery_cause == "transient_wait":
            parts.append(
                "RECOVERY (transient_wait): Target is loading. Poll/inspect expected state briefly without resubmitting."
            )
        elif self.last_recovery_cause == "repeated_failure":
            parts.append(
                "RECOVERY (repeated_failure): Two identical failures occurred on unchanged screen evidence. "
                "Automatic replanning is disabled (single-step guarded mode). Choose a different method or stop honestly."
            )
        return "\n".join(parts)
