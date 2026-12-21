"""UIA-guided setting interaction for Windows Settings and unfamiliar desktop applications."""

from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from backend.os_control.safety import SafetyViolation
from backend.os_control.ui_automation import UIAutomationInspector
from backend.os_control.windows_input import WindowsController
from backend.telemetry import trace


_POLICY_BANNER_TOKENS = (
    "managed by your organization",
    "some settings are hidden or managed",
    "access denied",
    "requires administrator",
    "contact your system administrator",
)


@dataclass
class _UiaSettingLease:
    window_title: str
    control_label: str
    prior_state: str
    applied_state: str


class UiaSettingAdapter:
    """Navigates moved settings panels by intent, checks UIA control state first, and verifies read-back."""

    def __init__(
        self,
        *,
        controller: WindowsController,
        inspector: UIAutomationInspector,
        poll_interval_s: float = 0.10,
        max_polls: int = 5,
        sleep_fn: Optional[Callable[[float], None]] = None,
    ):
        self.controller = controller
        self.inspector = inspector
        self.poll_interval_s = max(0.0, float(poll_interval_s))
        self.max_polls = max(1, int(max_polls))
        self._sleep = sleep_fn or controller.safety.sleep_interruptible
        self._leases: Dict[Tuple[str, str], _UiaSettingLease] = {}

    @staticmethod
    def _norm(text: str) -> str:
        return " ".join(str(text or "").casefold().split())

    def _ensure_foreground(self, window_title: str) -> Dict[str, object]:
        active = self.controller.get_active_window() or {}
        act_title = str(active.get("title") or "")
        if not act_title or self._norm(window_title) not in self._norm(act_title):
            raise SafetyViolation(
                f"Expected window {window_title!r} in foreground, found {act_title!r}."
            )
        return active

    def _scan_all(self) -> List[Dict[str, object]]:
        return list(self.inspector.scan_elements(timeout_s=0.65) or [])

    def _find_exact_control(
        self,
        elements: Sequence[Dict[str, object]],
        label: str,
        *,
        allowed_types: Optional[Sequence[str]] = None,
    ) -> Tuple[Optional[Dict[str, object]], str]:
        want = self._norm(label)
        matches = [
            e for e in elements
            if self._norm(str(e.get("name") or "")) == want
            and (not allowed_types or str(e.get("control_type") or "") in allowed_types)
        ]
        if not matches:
            return None, "missing"
        if len(matches) > 1:
            return None, "ambiguous"
        return matches[0], "exact"

    def _has_policy_banner(self, elements: Sequence[Dict[str, object]]) -> bool:
        for el in elements:
            text = f"{el.get('name', '')} {el.get('help', '')}".casefold()
            if any(tok in text for tok in _POLICY_BANNER_TOKENS):
                return True
        return False

    def _click_verified(self, target: Dict[str, object], expected_hwnd: object) -> None:
        nx = float(target["x"])
        ny = float(target["y"])
        want_name = self._norm(str(target.get("name") or ""))
        want_type = str(target.get("control_type") or "")

        def guard(*_args):
            active = self.controller.get_active_window() or {}
            if expected_hwnd and active.get("hwnd") != expected_hwnd:
                raise SafetyViolation("Window changed before clicking setting control.")
            chain = self.inspector.elements_at_point(nx, ny)
            if not chain:
                raise SafetyViolation("Setting control disappeared before press.")
            top = chain[0]
            if top.get("enabled") is False:
                raise SafetyViolation("Setting control is disabled.")
            if self._norm(str(top.get("name") or "")) != want_name or str(top.get("control_type") or "") != want_type:
                raise SafetyViolation("Different control under cursor; aborted setting toggle.")

        self.controller.click(nx, ny, button="left", clicks=1, before_press=guard)

    @staticmethod
    def _read_control_state(ctrl: Dict[str, object]) -> Optional[str]:
        raw = str(ctrl.get("state") or "").strip().lower()
        if raw in {"on", "off", "selected", "unselected", "indeterminate"}:
            return raw
        return None

    def _navigate_to_control(
        self,
        *,
        window_title: str,
        control_label: str,
        navigation_labels: Sequence[str],
    ) -> Tuple[Optional[Dict[str, object]], str, List[Dict[str, object]]]:
        active = self._ensure_foreground(window_title)
        elements = self._scan_all()
        ctrl, status = self._find_exact_control(
            elements,
            control_label,
            allowed_types=("CheckBox", "RadioButton", "Button", "ComboBox", "SplitButton"),
        )
        if ctrl is not None or status == "ambiguous":
            return ctrl, status, elements

        # Menu or section may have moved: inspect semantic navigation labels by intent.
        for nav_label in navigation_labels:
            nav, nav_status = self._find_exact_control(
                elements,
                nav_label,
                allowed_types=("ListItem", "MenuItem", "TabItem", "TreeItem", "Button", "Hyperlink"),
            )
            if nav is not None and nav.get("enabled", True) is not False:
                self._click_verified(nav, active.get("hwnd"))
                if self.poll_interval_s > 0:
                    self._sleep(self.poll_interval_s)
                self._ensure_foreground(window_title)
                elements = self._scan_all()
                ctrl, status = self._find_exact_control(
                    elements,
                    control_label,
                    allowed_types=("CheckBox", "RadioButton", "Button", "ComboBox", "SplitButton"),
                )
                if ctrl is not None or status == "ambiguous":
                    return ctrl, status, elements
            elif nav_status == "ambiguous":
                return None, "ambiguous", elements

        return None, "missing", elements

    def apply_toggle(
        self,
        *,
        window_title: str,
        control_label: str,
        desired_state: str,
        navigation_labels: Sequence[str] = (),
    ) -> Dict[str, object]:
        desired = desired_state.strip().lower()
        if desired not in {"on", "off", "selected"}:
            return {"ok": False, "reason": "invalid_value", "error": f"Unsupported UIA state {desired_state!r}."}

        try:
            active = self._ensure_foreground(window_title)
            ctrl, status, elements = self._navigate_to_control(
                window_title=window_title,
                control_label=control_label,
                navigation_labels=navigation_labels,
            )
        except SafetyViolation as exc:
            return {"ok": False, "status": "blocked", "reason": "focus_mismatch", "error": str(exc)}

        if status == "ambiguous":
            return {
                "ok": False,
                "status": "needs_user",
                "reason": "ambiguous_control",
                "error": f"Multiple controls named {control_label!r} exist in {window_title!r}.",
            }
        if ctrl is None:
            if self._has_policy_banner(elements):
                return {
                    "ok": False,
                    "status": "needs_user",
                    "reason": "policy_blocked",
                    "error": f"Setting {control_label!r} is hidden or managed by policy.",
                }
            return {
                "ok": False,
                "status": "needs_user",
                "reason": "control_not_found",
                "error": f"Could not locate {control_label!r} in {window_title!r}.",
            }

        if ctrl.get("enabled") is False or self._has_policy_banner(elements):
            trace("OS", "uia_setting_handoff", f"{control_label!r} is disabled/managed", level="warn",
                  meta={"window": window_title, "control": control_label, "reason": "policy_blocked"})
            return {
                "ok": False,
                "status": "needs_user",
                "reason": "policy_blocked",
                "verified": False,
                "error": f"Control {control_label!r} in {window_title!r} is disabled or managed by policy.",
            }

        current_state = self._read_control_state(ctrl)
        if current_state is None:
            return {
                "ok": False,
                "status": "unknown",
                "reason": "unreadable_state",
                "verified": False,
                "error": f"Control {control_label!r} does not expose a verifiable UIA toggle/selection state.",
            }

        if current_state == desired:
            return {
                "ok": True,
                "verified": True,
                "already_correct": True,
                "changed": False,
                "state": current_state,
                "detail": f"{control_label!r} in {window_title!r} is already {desired!r}.",
            }

        try:
            self._click_verified(ctrl, active.get("hwnd"))
        except SafetyViolation as exc:
            return {"ok": False, "status": "blocked", "reason": "click_rejected", "verified": False, "error": str(exc)}

        observed: Optional[str] = None
        for attempt in range(1, self.max_polls + 1):
            if self.poll_interval_s > 0:
                self._sleep(self.poll_interval_s)
            refreshed_list = self._scan_all()
            refreshed, ref_status = self._find_exact_control(
                refreshed_list,
                control_label,
                allowed_types=("CheckBox", "RadioButton", "Button", "ComboBox", "SplitButton"),
            )
            if ref_status == "exact" and refreshed is not None:
                observed = self._read_control_state(refreshed)
                if observed == desired:
                    key = (self._norm(window_title), self._norm(control_label))
                    self._leases[key] = _UiaSettingLease(
                        window_title=window_title,
                        control_label=control_label,
                        prior_state=current_state,
                        applied_state=desired,
                    )
                    return {
                        "ok": True,
                        "verified": True,
                        "already_correct": False,
                        "changed": True,
                        "prior_state": current_state,
                        "state": observed,
                        "polls": attempt,
                        "detail": f"Updated {control_label!r} in {window_title!r} to {observed!r}.",
                    }

        return {
            "ok": False,
            "status": "unknown",
            "reason": "readback_mismatch",
            "verified": False,
            "changed": False,
            "observed_state": observed,
            "error": f"Clicked {control_label!r}, but UIA state remained {observed!r} instead of {desired!r}.",
        }

    def restore_last(self, window_title: str, control_label: str) -> Dict[str, object]:
        key = (self._norm(window_title), self._norm(control_label))
        lease = self._leases.get(key)
        if lease is None:
            return {"ok": True, "restored": False, "verified": True, "reason": "not_owned"}

        try:
            active = self._ensure_foreground(window_title)
        except SafetyViolation as exc:
            return {"ok": False, "restored": False, "verified": False, "reason": "focus_mismatch", "error": str(exc)}

        elements = self._scan_all()
        ctrl, status = self._find_exact_control(
            elements,
            control_label,
            allowed_types=("CheckBox", "RadioButton", "Button", "ComboBox", "SplitButton"),
        )
        if status != "exact" or ctrl is None:
            return {"ok": False, "restored": False, "verified": False, "reason": "control_not_found"}

        current = self._read_control_state(ctrl)
        if current != lease.applied_state:
            self._leases.pop(key, None)
            return {
                "ok": True,
                "restored": False,
                "verified": True,
                "state": current,
                "reason": "user_modified",
            }

        self._click_verified(ctrl, active.get("hwnd"))
        self._leases.pop(key, None)
        for attempt in range(1, self.max_polls + 1):
            if self.poll_interval_s > 0:
                self._sleep(self.poll_interval_s)
            refreshed, ref_status = self._find_exact_control(
                self._scan_all(),
                control_label,
                allowed_types=("CheckBox", "RadioButton", "Button", "ComboBox", "SplitButton"),
            )
            if ref_status == "exact" and refreshed is not None:
                obs = self._read_control_state(refreshed)
                if obs == lease.prior_state:
                    return {"ok": True, "restored": True, "verified": True, "state": obs, "polls": attempt}

        return {"ok": False, "restored": False, "verified": False, "reason": "readback_mismatch"}
