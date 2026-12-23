"""Typed preference sources. No production write primitive is exported."""
from dataclasses import dataclass
import os
import sys
import threading
from types import MappingProxyType
from . import native
from .models import DirectCapabilitySpec, SettingsSafetyError
from .taxonomy import TAXONOMY_BY_ID
from .routes import BUILDS


class SettingProviderError(RuntimeError):
    def __init__(self, message="", *, reason, needs_user=True):
        super().__init__(message or reason)
        self.reason, self.needs_user = reason, needs_user


@dataclass(frozen=True)
class Snapshot:
    value: str
    revision: int
    source: str
    policy: str
    stored: str = "present"


_SCOPES = {
    "apps_theme": "windows_apps", "system_theme": "windows_shell",
    "transparency_effects": "windows_shell", "show_file_extensions": "file_explorer",
    "show_hidden_files": "file_explorer", "clipboard_history": "windows_system",
    "game_mode": "windows_gaming", "reduce_animations": "windows_a11y",
}
DIRECT_CAPABILITIES = MappingProxyType({
    k: DirectCapabilitySpec(k, e.title, scope, e.risk_tier, e.allowed_values,
                            e.ms_settings_uri, e.min_os_build, e.caution_note)
    for k, scope in _SCOPES.items() for e in (TAXONOMY_BY_ID[k],)
})
if set(_SCOPES) != {e.id for e in TAXONOMY_BY_ID.values() if e.supports_direct_api}:
    raise RuntimeError("Unreviewed adapter")

_COLOR = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
_ADV = r"Software\Microsoft\Windows\CurrentVersion\Explorer\Advanced"
_CPL = r"Software\Microsoft\Windows\CurrentVersion\Policies"
_DWM = r"Software\Policies\Microsoft\Windows\DWM"
_SYSTEM = r"Software\Policies\Microsoft\Windows\System"
# Tuple order follows raw REG_DWORD 0,1 unless an explicit offset is present.
_BINDINGS = MappingProxyType({
    "apps_theme": (_COLOR, "AppsUseLightTheme", 0, ("dark", "light")),
    "system_theme": (_COLOR, "SystemUsesLightTheme", 0, ("dark", "light")),
    "transparency_effects": (_COLOR, "EnableTransparency", 0, ("off", "on")),
    "show_file_extensions": (_ADV, "HideFileExt", 0, ("on", "off")),
    "show_hidden_files": (_ADV, "Hidden", 1, ("on", "off")),
    "clipboard_history": (r"Software\Microsoft\Clipboard", "EnableClipboardHistory", 0, ("off", "on")),
    "game_mode": (r"Software\Microsoft\GameBar", "AutoGameModeEnabled", 0, ("off", "on")),
    "reduce_animations": (r"Control Panel\Desktop\WindowMetrics", "MinAnimate", 0, ("off", "on")),
})
# These rules are vetoes. Their absence is never proof of permission.
_GLOBAL_RULE = (("user", _CPL + r"\Explorer", "NoControlPanel", 1),)
_COLOR_RULE = (("user", _CPL + r"\System", "NoDispAppearancePage", 1),)
_FOLDER_RULE = (("user", _CPL + r"\Explorer", "NoFolderOptions", 1),)
_RULES = MappingProxyType({
    "apps_theme": _COLOR_RULE, "system_theme": _COLOR_RULE, "transparency_effects": _COLOR_RULE,
    "show_file_extensions": _FOLDER_RULE, "show_hidden_files": _FOLDER_RULE,
    "clipboard_history": (("machine", _SYSTEM, "AllowClipboardHistory", 0),),
    "reduce_animations": tuple((h, _DWM, "DisallowAnimations", 1) for h in ("machine", "user")),
    "game_mode": (),
})


def _require(setting, build):
    spec = DIRECT_CAPABILITIES.get(setting) if type(setting) is str else None
    if spec is None:
        raise SettingProviderError(reason="unsupported_setting")
    if type(build) is not int or build not in BUILDS or build < spec.min_os_build:
        raise SettingProviderError(reason="unsupported_os")
    return spec


def _policy(reg, setting):
    results = []
    for scope, key, name, veto in _GLOBAL_RULE + _RULES[setting]:
        root = reg.HKEY_LOCAL_MACHINE if scope == "machine" else reg.HKEY_CURRENT_USER
        try:
            with reg.OpenKey(root, key, 0, reg.KEY_QUERY_VALUE | reg.KEY_WOW64_64KEY) as handle:
                raw, kind = reg.QueryValueEx(handle, name)
        except FileNotFoundError:
            continue
        except OSError as error:
            raise SettingProviderError(reason="policy_unknown") from error
        if kind != reg.REG_DWORD or type(raw) is not int or raw not in (0, 1):
            raise SettingProviderError(reason="policy_unknown")
        if raw == veto:
            raise SettingProviderError(reason="policy_blocked")
        results.append(name)
    if not _RULES[setting]:
        return "unmapped_read_only"
    return "no_veto_observed" if not results else "nonblocking_value"


def _stored(reg, setting):
    key, name, offset, values = _BINDINGS[setting]
    try:
        handle = reg.OpenKey(reg.HKEY_CURRENT_USER, key, 0,
                             reg.KEY_QUERY_VALUE | reg.KEY_WOW64_64KEY)
    except FileNotFoundError:
        return None, "missing_key"
    with handle:
        try:
            raw, kind = reg.QueryValueEx(handle, name)
        except FileNotFoundError:
            return None, "missing_value"
    if setting == "reduce_animations":
        if kind != reg.REG_SZ or type(raw) is not str or raw not in ("0", "1"):
            raise SettingProviderError(reason="invalid_storage")
        return values[int(raw)], "present"
    if kind != reg.REG_DWORD or type(raw) is not int or raw - offset not in (0, 1):
        raise SettingProviderError(reason="invalid_storage")
    return values[raw - offset], "present"


def _observe(reg, setting):
    # Only called for validated IDs. No value supplied by a caller is a registry selector.
    policy = _policy(reg, setting)
    value, stored = _stored(reg, setting)
    if setting in ("show_hidden_files", "show_file_extensions", "reduce_animations"):
        if setting == "reduce_animations":
            observed, source = native.read_animations(), "SPI_GETANIMATION"
        else:
            observed, source = native.read_explorer(setting), "SHGetSettings"
        if value is not None and value != observed:
            raise SettingProviderError(reason="storage_runtime_disagree")
        return Snapshot(observed, 0, source, policy, stored)
    if value is None:
        raise SettingProviderError(reason=stored)
    return Snapshot(value, 0, "hkcu_preference", policy)


def host_build():
    if os.name == "nt" and hasattr(sys, "getwindowsversion"):
        v = sys.getwindowsversion()
        if v.major == 10 and v.product_type == 1:
            return v.build
    return 0


class WindowsRegistryProvider:
    """Interactive desktop client only. Registry versioning cannot prove ownership."""
    atomic_writes = False
    write_enabled = False
    MIN_BUILD = 17763

    def __init__(self, *, os_version=None, write_enabled=None):
        actual = host_build()
        self.build = actual if os_version is None or os_version == (10, 0, actual) else 0
        if write_enabled is not None and write_enabled is not False:
            raise SettingsSafetyError("Native writes require a proven conditional backend")

    def is_supported(self):
        return self.build in BUILDS and self.build == host_build()

    def snapshot(self, setting):
        _require(setting, self.build)
        if not self.is_supported():
            raise SettingProviderError(reason="unsupported_os")
        try:
            import winreg
            return _observe(winreg, setting)
        except PermissionError as error:
            raise SettingProviderError(reason="access_denied") from error
        except (OSError, ImportError, AttributeError) as error:
            raise SettingProviderError(reason="read_failed") from error

    def read(self, setting):
        return self.snapshot(setting).value

    def write(self, setting, value):
        raise SettingProviderError(reason="ownership_unavailable")


class FakeSettingsProvider:
    """Test only. The lock covers *every* simulated writer including manual changes."""
    atomic_writes = True

    def __init__(self, initial=None, *, propagation_reads=0, ignore_writes=False,
                 policy_blocked=None, access_denied=None, build=26200):
        self.build = build
        self._lock = threading.RLock()
        self._values = dict(apps_theme="light", system_theme="light", transparency_effects="on",
                            show_file_extensions="off", show_hidden_files="off",
                            clipboard_history="off", game_mode="on", reduce_animations="on")
        self._values.update(initial or {})
        self._rev = dict.fromkeys(self._values, 0)
        self._writes = dict.fromkeys(self._values, 0)
        self._pending = {}
        self._manual = set()
        self.propagation_reads = propagation_reads
        self.ignore_writes = ignore_writes
        self.policy_blocked = set(policy_blocked or ())
        self.access_denied = set(access_denied or ())

    def generation(self, setting):
        with self._lock:
            return self._rev[setting]

    def was_user_modified(self, setting):
        with self._lock:
            return setting in self._manual

    def write_count(self, setting):
        with self._lock:
            return self._writes[setting]

    def simulate_user_change(self, setting, value):
        with self._lock:
            if value not in _require(setting, self.build).allowed_values:
                raise SettingsSafetyError("Disallowed value")
            self._pending.pop(setting, None)
            self._values[setting] = value
            self._rev[setting] += 1
            self._manual.add(setting)

    def snapshot(self, setting):
        with self._lock:
            _require(setting, self.build)
            if setting in self.policy_blocked:
                raise SettingProviderError(reason="policy_blocked")
            if setting in self.access_denied:
                raise SettingProviderError(reason="access_denied")
            if setting in self._pending:
                remaining, target = self._pending[setting]
                if remaining > 0:
                    self._pending[setting] = remaining - 1, target
                else:
                    self._values[setting] = target
                    self._pending.pop(setting)
            return Snapshot(self._values[setting], self._rev[setting], "simulation", "simulated_clear")

    def read(self, setting):
        return self.snapshot(setting).value

    def compare_write(self, setting, expected, desired):
        """Return the committed revision from inside the same critical section."""
        with self._lock:
            spec = _require(setting, self.build)
            if type(desired) is not str or desired not in spec.allowed_values:
                raise SettingsSafetyError("Disallowed value")
            if setting in self._pending or self.snapshot(setting) != expected:
                raise SettingProviderError(reason="conflict")
            self._writes[setting] += 1
            self._manual.discard(setting)
            self._rev[setting] += 1
            if not self.ignore_writes:
                if self.propagation_reads:
                    self._pending[setting] = self.propagation_reads, desired
                else:
                    self._values[setting] = desired
            return self._rev[setting]
