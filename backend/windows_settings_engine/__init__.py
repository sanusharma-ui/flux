"""Standalone, risk-aware Windows 10 & 11 Settings Engine."""

from .controller import WindowsSettingsEngine, Approval, ApprovalRequest
from .journal import RecoveryJournal
from .routes import resolve, Route
from .models import DirectCapabilitySpec, PolicyDecision, RiskTier, SettingEntry, SettingsSafetyError
from .providers import DIRECT_CAPABILITIES, FakeSettingsProvider, SettingProviderError, WindowsRegistryProvider
from .safety import SettingsSafetyPolicy, validate_ms_settings_uri
from .taxonomy import SETTINGS_TAXONOMY, TAXONOMY_BY_ID, get_setting_entry, list_categories, search_settings

__all__ = [
    "Approval", "ApprovalRequest", "RecoveryJournal", "resolve", "Route",
    "DIRECT_CAPABILITIES",
    "DirectCapabilitySpec",
    "FakeSettingsProvider",
    "PolicyDecision",
    "RiskTier",
    "SETTINGS_TAXONOMY",
    "SettingEntry",
    "SettingProviderError",
    "SettingsSafetyError",
    "SettingsSafetyPolicy",
    "TAXONOMY_BY_ID",
    "WindowsRegistryProvider",
    "WindowsSettingsEngine",
    "get_setting_entry",
    "list_categories",
    "search_settings",
    "validate_ms_settings_uri",
]
