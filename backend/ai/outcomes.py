"""Shared evidence for desktop actions. No screen text or tool arguments in traces."""

from dataclasses import dataclass

from backend.telemetry import trace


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
            reason = "retry_blocked" if result.get("retry_blocked") else "tool_failed"
        elif result.get("verification_error"):
            reason = "capture_failed"
        elif tool == "browser_control" and result.get("confirmed"):
            effect, reason = "verified", "registration_confirmed"
        elif tool == "browser_control" and result.get("effect_verified"):
            effect, reason = "verified", result["state"]
        elif tool == "scroll" and result.get("effect_verified") is True:
            effect, reason = "verified", "pane_moved"
        elif tool in {"click_id", "click_element", "click"} and result.get("focus_matched"):
            effect, reason = "verified", "field_focused"
        elif tool == "focus_window" and result.get("effect_verified") is True:
            effect, reason = "verified", "window_focused"
        outcome = cls(tool, "delivered" if delivered else "unconfirmed", effect, reason)
        result.update(attempt_id=attempt_id, delivery=outcome.delivery, effect=effect,
                      effect_verified=effect == "verified", effect_reason=reason, goal_status="unknown")
        trace("OS", "action_outcome", f"{tool} / {outcome.delivery} / {reason}",
              meta={"mode": mode, **vars(outcome)})
        return outcome

    def proves_goal(self, goal, result, active):
        """Only exact single-purpose requests with a fresh matching read-back qualify."""
        if self.effect != "verified":
            return False
        request = " ".join(goal.casefold().split())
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
