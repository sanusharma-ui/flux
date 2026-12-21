"""Typed Windows and UIA setting adapters with read-back verification and safe restoration."""

from backend.os_control.settings.catalog import (
    FakeSettingProvider,
    SETTING_RULE,
    SETTING_TOOL,
    SettingCapability,
    SettingError,
    SettingLease,
    SettingsController,
    WindowsPersonalizeProvider,
)
from backend.os_control.settings.uia_settings import UiaSettingAdapter

__all__ = [
    "FakeSettingProvider",
    "SETTING_RULE",
    "SETTING_TOOL",
    "SettingCapability",
    "SettingError",
    "SettingLease",
    "SettingsController",
    "UiaSettingAdapter",
    "WindowsPersonalizeProvider",
]
