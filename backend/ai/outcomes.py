"""Shared evidence for desktop actions. No screen text or tool arguments in traces."""

from dataclasses import dataclass
import re

from backend.telemetry import trace
from backend.os_control.intent import click_label, matches_label


def link_feedback(before, after):
    """A foreground transition is useful evidence, but cannot prove the destination."""
    if (before.hwnd, before.window_title, before.current_url, before.browser_stamp) != (
            after.hwnd, after.window_title, after.current_url, after.browser_stamp):
        return "Window or document changed. Verify the actual destination before claiming success."
    return ("No navigation confirmed. Inspect the target, new tabs or loading state. "
            "Do not repeat the same point. Use another verified link method if necessary.")


_DARK_MODE_GOAL_RE = re.compile(
    r"\b(?:dark\s+mode|dark\s+theme)\b.*\b(?:on|enable|activate|chalu|laga|karo|kar\s+do|set|switch)\b"
    r"|\b(?:turn\s+on|enable|activate|switch\s+to|set)\b.*\b(?:dark\s+mode|dark\s+theme)\b",
    re.IGNORECASE,
)
_LIGHT_MODE_GOAL_RE = re.compile(
    r"\b(?:light\s+mode|light\s+theme)\b.*\b(?:on|enable|activate|chalu|laga|karo|kar\s+do|set|switch)\b"
    r"|\b(?:turn\s+on|enable|activate|switch\s+to|set)\b.*\b(?:light\s+mode|light\s+theme)\b"
    r"|\b(?:dark\s+mode)\b.*\b(?:off|disable|band)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ActionOutcome:
    tool: str
    delivery: str
    effect: str
    reason: str

    @classmethod
    def record(cls, tool, result, *, mode, attempt_id):
        delivered = result.get("ok") is True
        effect, reason = "unknown", "no_readback"
        if not delivered:
            if result.get("retry_blocked"):
                reason = "retry_blocked"
            elif tool in {"setting_control", "windows_settings"} and result.get("reason"):
                reason = str(result["reason"])
            else:
                reason = "tool_failed"
        elif result.get("verification_error"):
            reason = "capture_failed"
        elif tool == "setting_control" and result.get("verified") is True:
            effect = "verified"
            reason = "already_correct" if result.get("already_correct") else "setting_verified"
        elif tool == "set_slider":
            if result.get("verified") is True:
                effect, reason = "verified", "slider_verified"
            else:
                effect, reason = "unknown", "slider_unverified"
        elif tool == "browser_control" and result.get("confirmed"):
            effect, reason = "verified", "registration_confirmed"
        elif tool == "browser_control" and result.get("effect_verified"):
            effect, reason = "verified", result["state"]
        elif tool == "scroll" and result.get("effect_verified") is True:
            effect, reason = "verified", "pane_moved"
        elif tool in {"click_id", "click_element", "scroll_until_visible"} and result.get("observed_state"):
            effect, reason = "verified", "control_state_changed"
        elif result.get("control_type") == "CheckBox":
            reason = "state_unchanged" if result.get("unchanged_state") else "state_unconfirmed"
        elif tool in {"click_id", "click_element", "click"} and result.get("focus_matched"):
            effect, reason = "verified", "field_focused"
        elif tool == "focus_window" and result.get("effect_verified") is True:
            effect, reason = "verified", "window_focused"
        outcome = cls(tool, "delivered" if delivered else "unconfirmed", effect, reason)
        result.update(attempt_id=attempt_id, delivery=outcome.delivery, effect=effect,
                      effect_verified=effect == "verified", effect_reason=reason, goal_status="unknown")
        states = {key: result[key] for key in ("previous_state", "observed_state", "unchanged_state")
                  if result.get(key) in ("on", "off", "indeterminate", "selected", "unselected")}
        trace("OS", "action_outcome", f"{tool} / {outcome.delivery} / {reason}",
              meta={"mode": mode, **vars(outcome), **states})
        return outcome

    def proves_goal(self, goal, result, active):
        """Only exact single-purpose requests with a fresh matching read-back qualify."""
        if self.effect != "verified":
            return False
        request = " ".join(goal.casefold().split())
        if self.reason == "control_state_changed":
            label = click_label(goal)
            return bool(label and matches_label(label, result.get("element_name", ""))
                        and active.get("hwnd") == result.get("control_hwnd")
                        and active.get("title") == result.get("active_window")
                        and not request.startswith(("select ", "right ", "double ")))
        if self.tool == "setting_control":
            if result.get("verified") is not True or result.get("setting") != "apps_theme":
                return False
            if result.get("scope") != "windows_apps":
                return False
            val = str(result.get("value") or "").lower()
            if val == "dark" and _DARK_MODE_GOAL_RE.search(request) and not _LIGHT_MODE_GOAL_RE.search(request):
                return True
            if val == "light" and _LIGHT_MODE_GOAL_RE.search(request):
                return True
            return False
        if self.tool == "set_slider":
            return bool(result.get("verified") is True and active.get("title") == result.get("active_window"))
        if self.tool == "focus_window":
            title = str(result.get("active_window") or "")
            return bool(title and active.get("hwnd") == result.get("focused_hwnd")
                        and active.get("title") == title
                        and request == "focus window " + title.casefold())
        if self.tool == "scroll":
            direction = "up" if result.get("wheel_notches", 0) > 0 else "down"
            return bool(result.get("wheel_notches") and request == "scroll " + direction
                        and active.get("title") == result.get("active_window"))
        return False
