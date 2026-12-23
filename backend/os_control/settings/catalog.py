"""Typed Windows setting capability catalog with read-before-write, delayed read-back, and safe restore."""

from __future__ import annotations

from dataclasses import dataclass
import os
import sys
import threading
import time
from typing import Callable, Dict, Optional, Set, Tuple

from backend.telemetry import trace


SETTING_TOOL = {
    "name": "setting_control",
    "description": (
        "Read, apply, or restore a supported Windows preference as a verified desired state "
        "(e.g. apps_theme='dark'|'light' in scope='windows_apps'). Reads current value first, "
        "skips redundant writes, verifies propagation, and hands off on policy or ambiguous scope."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "operation": {"type": "string", "enum": ["read", "apply", "restore"]},
            "setting": {"type": "string", "enum": ["apps_theme"]},
            "scope": {"type": "string", "enum": ["windows_apps", "auto"]},
            "value": {"type": "string", "enum": ["dark", "light"]},
        },
        "required": ["operation", "setting", "scope"],
    },
}

SETTING_RULE = """
For Windows settings requests, take full UI control instead of merely guiding the user (except restricted security/account/recovery barriers):
- For apps dark/light mode (`apps_theme`), `setting_control` can read/apply/restore directly; leave already-matching settings untouched. If a specific app window (like Chrome/VS Code) is active and scope is unclear, clarify Windows vs that app first.
- For all other Windows settings (Night Light, Display, Sound/Volume, Brightness, Bluetooth, Wi-Fi, Notifications, Focus/DND, System Theme, Transparency, Game Mode, Power/Battery, Mouse/Touchpad, Privacy, Updates, Taskbar, etc.): call `windows_settings(operation="search", ...)` then `windows_settings(operation="open_page", setting=...)` (or follow manual path), and directly click/toggle the setting in the opened UI via `find_ui_elements` / `click_id` / `click_element` and verify on screen. Never stop at `open_page` or tell the user to click it manually just because `ownership_unavailable` / `no_direct_api` was returned.
- SENSITIVE ASK-USER PROTECTION: If `risk_tier == "sensitive_confirm"`, ask the user for brief confirmation (`ask_user` in Vision mode, or verbally in Live Voice mode) BEFORE toggling unless they already explicitly confirmed that sensitive change, then apply and verify it yourself.
- Only hand off to the user (open the page and guide cleanly) for `restricted_handoff` settings (Windows Security/Defender, Core Isolation, Firewall, UAC, BitLocker, Account/Sign-in/PIN/Passwords, Recovery/Reset, Developers/Sudo), passwords/credentials, or Group Policy blocks (`policy_blocked` / `access_denied`).
"""

if os.getenv("FLUX_SETTINGS_ADAPTER") == "0":
    SETTING_RULE = ""


class SettingError(RuntimeError):
    """Structured error for unsupported, blocked, or unreliable setting operations."""

    def __init__(self, message: str, *, reason: str, needs_user: bool = False):
        super().__init__(message)
        self.reason = reason
        self.needs_user = needs_user


@dataclass(frozen=True)
class SettingCapability:
    id: str
    title: str
    scope: str
    supported_os: str
    required_permissions: str
    allowed_values: Tuple[str, ...]
    read_fn: Callable[[], str]
    write_fn: Callable[[str], None]


@dataclass
class SettingLease:
    setting: str
    scope: str
    prior_value: str
    applied_value: str
    owned: bool
    provider_generation: int


class FakeSettingProvider:
    """Deterministic in-memory setting provider for offline unit and acceptance tests."""

    def __init__(
        self,
        initial: Optional[Dict[str, str]] = None,
        *,
        propagation_reads: int = 0,
        ignore_writes: bool = False,
        access_denied: bool = False,
        policy_blocked: bool = False,
        corrupt_readback: bool = False,
        supported: bool = True,
    ):
        self._values: Dict[str, str] = dict(initial or {"apps_theme": "light"})
        self._writes: Dict[str, int] = {}
        self._pending: Dict[str, Tuple[int, str]] = {}
        self._generations: Dict[str, int] = {k: 0 for k in self._values}
        self._user_modified: Set[str] = set()
        self.propagation_reads = max(0, int(propagation_reads))
        self.ignore_writes = bool(ignore_writes)
        self.access_denied = bool(access_denied)
        self.policy_blocked = bool(policy_blocked)
        self.corrupt_readback = bool(corrupt_readback)
        self.supported = bool(supported)

    def is_supported(self) -> bool:
        return self.supported

    def generation(self, setting: str) -> int:
        return self._generations.get(setting, 0)

    def was_user_modified(self, setting: str) -> bool:
        return setting in self._user_modified

    def write_count(self, setting: str) -> int:
        return self._writes.get(setting, 0)

    def read_independent(self, setting: str) -> Optional[str]:
        if setting in self._pending:
            return self._pending[setting][1]
        return self._values.get(setting)

    def simulate_user_change(self, setting: str, new_value: str) -> None:
        self._pending.pop(setting, None)
        self._values[setting] = new_value
        self._generations[setting] = self._generations.get(setting, 0) + 1
        self._user_modified.add(setting)

    def read(self, setting: str) -> str:
        if not self.supported:
            raise SettingError("Unsupported Windows build for this setting.", reason="unsupported_os", needs_user=True)
        if self.corrupt_readback:
            raise SettingError("Setting read-back returned corrupt data.", reason="unreliable_readback")
        if setting in self._pending:
            remaining, target = self._pending[setting]
            if remaining <= 0:
                self._values[setting] = target
                del self._pending[setting]
            else:
                self._pending[setting] = (remaining - 1, target)
        if setting not in self._values:
            raise SettingError(f"Unknown setting {setting!r}.", reason="unreliable_readback")
        return self._values[setting]

    def write(self, setting: str, value: str) -> None:
        if not self.supported:
            raise SettingError("Unsupported Windows build for this setting.", reason="unsupported_os", needs_user=True)
        if self.policy_blocked:
            raise SettingError(
                "This preference is managed by system policy and cannot be changed automatically.",
                reason="policy_blocked",
                needs_user=True,
            )
        if self.access_denied:
            raise SettingError(
                "Access denied while updating preference; user permission is required.",
                reason="access_denied",
                needs_user=True,
            )
        self._writes[setting] = self._writes.get(setting, 0) + 1
        self._user_modified.discard(setting)
        if self.ignore_writes:
            return
        self._generations[setting] = self._generations.get(setting, 0) + 1
        if self.propagation_reads > 0:
            self._pending[setting] = (self.propagation_reads, value)
        else:
            self._values[setting] = value


class WindowsPersonalizeProvider:
    """Typed HKCU Personalize registry adapter for Windows 10 (1809+) and Windows 11 apps_theme."""

    PERSONALIZE_KEY = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
    POLICY_KEY = r"Software\Policies\Microsoft\Windows\Personalization"
    VALUE_NAME = "AppsUseLightTheme"
    MIN_BUILD = 17763

    def __init__(
        self,
        *,
        os_version: Optional[Tuple[int, int, int]] = None,
        write_enabled: Optional[bool] = None,
    ):
        if os_version is not None:
            self._os_version = os_version
        elif os.name == "nt" and hasattr(sys, "getwindowsversion"):
            ver = sys.getwindowsversion()
            self._os_version = (int(ver.major), int(ver.minor), int(ver.build))
        else:
            self._os_version = (0, 0, 0)

        self._explicit_write = write_enabled
        self._generation = 0

    @property
    def write_enabled(self) -> bool:
        if self._explicit_write is not None:
            return bool(self._explicit_write)
        return os.getenv("FLUX_SETTINGS_WRITE") != "0"

    def is_supported(self) -> bool:
        major, _minor, build = self._os_version
        return os.name == "nt" and major >= 10 and build >= self.MIN_BUILD

    def generation(self, _setting: str) -> int:
        return self._generation

    def was_user_modified(self, _setting: str) -> bool:
        return False

    def _check_policy(self) -> None:
        if os.name != "nt":
            return
        import winreg

        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(root, self.POLICY_KEY, 0, winreg.KEY_READ) as key:
                    for policy_val in (self.VALUE_NAME, "NoChangingWallPaper", "Personalization"):
                        try:
                            winreg.QueryValueEx(key, policy_val)
                            raise SettingError(
                                "Theme preference is locked by Windows Group Policy.",
                                reason="policy_blocked",
                                needs_user=True,
                            )
                        except FileNotFoundError:
                            continue
            except FileNotFoundError:
                continue
            except PermissionError as exc:
                raise SettingError(
                    "Access denied while checking Windows personalization policy.",
                    reason="access_denied",
                    needs_user=True,
                ) from exc

    def read(self, setting: str) -> str:
        if setting != "apps_theme":
            raise SettingError(f"Unsupported Windows setting {setting!r}.", reason="unsupported_setting")
        if not self.is_supported():
            raise SettingError(
                "Windows Apps Theme requires Windows 10 build 17763 or newer.",
                reason="unsupported_os",
                needs_user=True,
            )
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.PERSONALIZE_KEY, 0, winreg.KEY_READ) as key:
                raw_val, reg_type = winreg.QueryValueEx(key, self.VALUE_NAME)
        except PermissionError as exc:
            raise SettingError(
                "Access denied reading Windows Personalize registry key.",
                reason="access_denied",
                needs_user=True,
            ) from exc
        except OSError as exc:
            raise SettingError(
                f"Could not read Windows theme preference: {exc}",
                reason="unreliable_readback",
            ) from exc

        if reg_type != winreg.REG_DWORD or raw_val not in (0, 1):
            raise SettingError("Unexpected registry value for AppsUseLightTheme.", reason="unreliable_readback")
        return "dark" if int(raw_val) == 0 else "light"

    def write(self, setting: str, value: str) -> None:
        if setting != "apps_theme":
            raise SettingError(f"Unsupported Windows setting {setting!r}.", reason="unsupported_setting")
        if not self.is_supported():
            raise SettingError(
                "Windows Apps Theme requires Windows 10 build 17763 or newer.",
                reason="unsupported_os",
                needs_user=True,
            )
        self._check_policy()
        if not self.write_enabled:
            raise SettingError(
                "Direct Windows setting writes require FLUX_SETTINGS_WRITE=1 or manual confirmation in Settings.",
                reason="write_disabled",
                needs_user=True,
            )
        if value not in ("dark", "light"):
            raise SettingError(f"Disallowed value {value!r}.", reason="invalid_value")

        import winreg

        dword = 0 if value == "dark" else 1
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                self.PERSONALIZE_KEY,
                0,
                winreg.KEY_SET_VALUE | winreg.KEY_READ,
            ) as key:
                winreg.SetValueEx(key, self.VALUE_NAME, 0, winreg.REG_DWORD, dword)
            self._generation += 1
        except PermissionError as exc:
            raise SettingError(
                "Access denied writing Windows theme preference.",
                reason="access_denied",
                needs_user=True,
            ) from exc
        except OSError as exc:
            raise SettingError(f"Failed writing Windows theme preference: {exc}", reason="write_failed") from exc


_WINDOWS_SHELL_TITLES = frozenset({"", "(none)", "settings", "windows settings", "program manager", "flux hud"})


class SettingsController:
    """Enforces capability catalog bounds, read-before-write, propagation polling, and safe restoration."""

    def __init__(
        self,
        provider: Optional[object] = None,
        *,
        sleep_fn: Callable[[float], None] = time.sleep,
        poll_interval_s: float = 0.08,
        max_polls: int = 5,
    ):
        self.provider = provider or WindowsPersonalizeProvider()
        self._sleep = sleep_fn
        self.poll_interval_s = max(0.0, float(poll_interval_s))
        self.max_polls = max(1, int(max_polls))
        self._lock = threading.RLock()
        self._disabled: Set[str] = set()
        self._leases: Dict[Tuple[str, str], SettingLease] = {}
        self._catalog: Dict[str, SettingCapability] = {
            "apps_theme": SettingCapability(
                id="apps_theme",
                title="Windows App Mode (Dark / Light)",
                scope="windows_apps",
                supported_os="Windows 10 (1809+) / Windows 11",
                required_permissions="current_user",
                allowed_values=("dark", "light"),
                read_fn=lambda: self.provider.read("apps_theme"),
                write_fn=lambda val: self.provider.write("apps_theme", val),
            ),
        }

    def is_capability_enabled(self, setting_id: str) -> bool:
        disabled_env = {
            s.strip().lower()
            for s in os.getenv("FLUX_DISABLE_SETTINGS", "").split(",")
            if s.strip()
        }
        return setting_id in self._catalog and setting_id not in self._disabled and setting_id not in disabled_env

    def disable_capability(self, setting_id: str) -> None:
        with self._lock:
            self._disabled.add(setting_id)

    def enable_capability(self, setting_id: str) -> None:
        with self._lock:
            self._disabled.discard(setting_id)

    def _verify_value(self, cap: SettingCapability, expected: str) -> Tuple[bool, Optional[str], int]:
        last_val: Optional[str] = None
        for attempt in range(1, self.max_polls + 1):
            observed = cap.read_fn()
            if observed not in cap.allowed_values:
                raise SettingError(
                    f"Read-back returned invalid value {observed!r}.",
                    reason="unreliable_readback",
                )
            last_val = observed
            if observed == expected:
                return True, observed, attempt
            if attempt < self.max_polls and self.poll_interval_s > 0:
                self._sleep(self.poll_interval_s)
        return False, last_val, self.max_polls

    def execute(self, params: Dict[str, object]) -> Dict[str, object]:
        with self._lock:
            op = str(params.get("operation") or "").strip().lower()
            setting = str(params.get("setting") or "").strip().lower()
            scope = str(params.get("scope") or "").strip().lower()
            active_win = str(params.get("active_window") or "").strip()

            if op not in {"read", "apply", "restore"}:
                return {
                    "ok": False,
                    "action": "setting_control",
                    "reason": "invalid_operation",
                    "error": f"Unsupported setting operation {op!r}.",
                }
            if setting not in self._catalog:
                return {
                    "ok": False,
                    "action": "setting_control",
                    "reason": "unknown_setting",
                    "error": f"Setting {setting!r} is not in the capability catalog.",
                }

            cap = self._catalog[setting]

            if scope in {"", "auto", "ambiguous"}:
                if active_win.casefold() not in _WINDOWS_SHELL_TITLES:
                    msg = (
                        f"Scope is ambiguous while {active_win!r} is open: confirm whether you want "
                        "Windows system/apps theme or only this application's theme."
                    )
                    trace("OS", "setting_handoff", msg, level="warn", meta={"setting": setting, "reason": "ambiguous_scope"})
                    return {
                        "ok": False,
                        "action": "setting_control",
                        "operation": op,
                        "setting": setting,
                        "scope": scope or "auto",
                        "status": "needs_user",
                        "reason": "ambiguous_scope",
                        "error": msg,
                    }
                scope = cap.scope

            if scope != cap.scope:
                msg = f"Setting {setting!r} supports scope {cap.scope!r}, not {scope!r}."
                return {
                    "ok": False,
                    "action": "setting_control",
                    "operation": op,
                    "setting": setting,
                    "scope": scope,
                    "status": "needs_user",
                    "reason": "ambiguous_scope",
                    "error": msg,
                }

            if not self.is_capability_enabled(setting):
                return {
                    "ok": False,
                    "action": "setting_control",
                    "operation": op,
                    "setting": setting,
                    "scope": scope,
                    "reason": "capability_disabled",
                    "error": f"Setting capability {setting!r} is disabled due to unreliable read-back or policy.",
                }

            try:
                current = cap.read_fn()
                if current not in cap.allowed_values:
                    raise SettingError(f"Invalid read-back value {current!r}.", reason="unreliable_readback")
            except SettingError as exc:
                if exc.reason == "unreliable_readback":
                    self.disable_capability(setting)
                status = "needs_user" if exc.needs_user else "failed"
                trace("OS", "setting_error", str(exc), level="warn" if exc.needs_user else "error",
                      meta={"setting": setting, "reason": exc.reason})
                return {
                    "ok": False,
                    "action": "setting_control",
                    "operation": op,
                    "setting": setting,
                    "scope": scope,
                    "status": status,
                    "reason": exc.reason,
                    "verified": False,
                    "error": str(exc),
                }

            if op == "read":
                detail = f"{cap.title} is currently {current!r} (scope={scope})"
                trace("OS", "setting_read", detail, level="ok", meta={"setting": setting, "scope": scope, "value": current})
                return {
                    "ok": True,
                    "action": "setting_control",
                    "operation": "read",
                    "setting": setting,
                    "scope": scope,
                    "value": current,
                    "verified": True,
                    "changed": False,
                    "detail": detail,
                }

            if op == "apply":
                desired = str(params.get("value") or "").strip().lower()
                if desired not in cap.allowed_values:
                    return {
                        "ok": False,
                        "action": "setting_control",
                        "operation": "apply",
                        "setting": setting,
                        "scope": scope,
                        "reason": "invalid_value",
                        "verified": False,
                        "error": f"Value {desired!r} is not allowed for {setting!r} (allowed: {cap.allowed_values}).",
                    }

                if current == desired:
                    detail = f"{cap.title} is already {desired!r}; verified with no write."
                    trace("OS", "setting_verified", detail, level="ok",
                          meta={"setting": setting, "scope": scope, "value": desired, "already_correct": True})
                    return {
                        "ok": True,
                        "action": "setting_control",
                        "operation": "apply",
                        "setting": setting,
                        "scope": scope,
                        "value": current,
                        "prior_value": current,
                        "already_correct": True,
                        "changed": False,
                        "verified": True,
                        "polls": 1,
                        "detail": detail,
                    }

                try:
                    cap.write_fn(desired)
                    matched, observed, polls = self._verify_value(cap, desired)
                except SettingError as exc:
                    if exc.reason == "unreliable_readback":
                        self.disable_capability(setting)
                    status = "needs_user" if exc.needs_user else "failed"
                    trace("OS", "setting_handoff" if exc.needs_user else "setting_error", str(exc),
                          level="warn" if exc.needs_user else "error",
                          meta={"setting": setting, "reason": exc.reason})
                    return {
                        "ok": False,
                        "action": "setting_control",
                        "operation": "apply",
                        "setting": setting,
                        "scope": scope,
                        "status": status,
                        "reason": exc.reason,
                        "verified": False,
                        "changed": False,
                        "error": str(exc),
                    }

                if not matched:
                    self.disable_capability(setting)
                    self._leases.pop((setting, scope), None)
                    err = (
                        f"Applied {desired!r} to {cap.title}, but read-back still reported {observed!r} "
                        f"after {polls} checks. Capability disabled to prevent unsafe retries."
                    )
                    trace("OS", "setting_mismatch", err, level="error",
                          meta={"setting": setting, "expected": desired, "observed": observed, "polls": polls})
                    return {
                        "ok": False,
                        "action": "setting_control",
                        "operation": "apply",
                        "setting": setting,
                        "scope": scope,
                        "status": "unknown",
                        "reason": "readback_mismatch",
                        "verified": False,
                        "changed": False,
                        "observed_value": observed,
                        "polls": polls,
                        "error": err,
                    }

                gen_fn = getattr(self.provider, "generation", None)
                gen = int(gen_fn(setting)) if callable(gen_fn) else 0
                self._leases[(setting, scope)] = SettingLease(
                    setting=setting,
                    scope=scope,
                    prior_value=current,
                    applied_value=desired,
                    owned=True,
                    provider_generation=gen,
                )
                detail = f"Changed {cap.title} from {current!r} to {desired!r} and verified via read-back."
                trace("OS", "setting_verified", detail, level="ok",
                      meta={"setting": setting, "scope": scope, "prior": current, "value": desired, "polls": polls})
                return {
                    "ok": True,
                    "action": "setting_control",
                    "operation": "apply",
                    "setting": setting,
                    "scope": scope,
                    "prior_value": current,
                    "value": observed,
                    "already_correct": False,
                    "changed": True,
                    "verified": True,
                    "polls": polls,
                    "detail": detail,
                }

            # op == "restore"
            lease = self._leases.get((setting, scope))
            if lease is None or not lease.owned:
                return {
                    "ok": True,
                    "action": "setting_control",
                    "operation": "restore",
                    "setting": setting,
                    "scope": scope,
                    "restored": False,
                    "verified": True,
                    "value": current,
                    "reason": "not_owned",
                    "detail": f"No owned change to restore for {cap.title}; current value {current!r} preserved.",
                }

            if lease.prior_value not in cap.allowed_values:
                self._leases.pop((setting, scope), None)
                return {
                    "ok": False,
                    "action": "setting_control",
                    "operation": "restore",
                    "setting": setting,
                    "scope": scope,
                    "restored": False,
                    "verified": False,
                    "reason": "invalid_prior_value",
                    "error": "Recorded prior value is no longer valid; skipped restoration.",
                }

            user_mod_fn = getattr(self.provider, "was_user_modified", None)
            gen_fn = getattr(self.provider, "generation", None)
            gen_changed = callable(gen_fn) and int(gen_fn(setting)) != lease.provider_generation
            user_changed = (callable(user_mod_fn) and bool(user_mod_fn(setting))) or gen_changed or current != lease.applied_value
            if user_changed:
                self._leases.pop((setting, scope), None)
                detail = f"Preserved user change ({current!r}) made during the task; skipped automatic restore."
                trace("OS", "setting_restore_skipped", detail, level="info",
                      meta={"setting": setting, "current": current, "reason": "user_modified"})
                return {
                    "ok": True,
                    "action": "setting_control",
                    "operation": "restore",
                    "setting": setting,
                    "scope": scope,
                    "restored": False,
                    "verified": True,
                    "value": current,
                    "reason": "user_modified",
                    "detail": detail,
                }

            try:
                cap.write_fn(lease.prior_value)
                matched, observed, polls = self._verify_value(cap, lease.prior_value)
            except SettingError as exc:
                if exc.reason == "unreliable_readback":
                    self.disable_capability(setting)
                return {
                    "ok": False,
                    "action": "setting_control",
                    "operation": "restore",
                    "setting": setting,
                    "scope": scope,
                    "restored": False,
                    "verified": False,
                    "reason": exc.reason,
                    "error": str(exc),
                }

            self._leases.pop((setting, scope), None)
            if not matched:
                self.disable_capability(setting)
                return {
                    "ok": False,
                    "action": "setting_control",
                    "operation": "restore",
                    "setting": setting,
                    "scope": scope,
                    "restored": False,
                    "verified": False,
                    "reason": "readback_mismatch",
                    "observed_value": observed,
                    "error": f"Restore wrote {lease.prior_value!r}, but read-back returned {observed!r}.",
                }

            detail = f"Restored {cap.title} to original value {observed!r} and verified read-back."
            trace("OS", "setting_restored", detail, level="ok",
                  meta={"setting": setting, "scope": scope, "value": observed, "polls": polls})
            return {
                "ok": True,
                "action": "setting_control",
                "operation": "restore",
                "setting": setting,
                "scope": scope,
                "restored": True,
                "verified": True,
                "value": observed,
                "polls": polls,
                "detail": detail,
            }
