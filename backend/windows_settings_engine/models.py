"""Typed models and exceptions for the standalone Windows Settings Engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Tuple


RiskTier = Literal[
    "safe_read",
    "reversible_preference",
    "sensitive_confirm",
    "restricted_handoff",
]


class SettingsSafetyError(ValueError):
    """Raised when a requested Windows setting violates policy, URI, or value invariants."""


@dataclass(frozen=True)
class SettingEntry:
    """Catalog entry describing a Windows 10/11 setting (including complex/sensitive pages)."""

    id: str
    title: str
    category: str
    ms_settings_uri: str
    risk_tier: RiskTier
    sub_path: str
    summary: str
    keywords: Tuple[str, ...] = ()
    # Schema support only. Runtime build, policy and provider may narrow it.
    supports_direct_api: bool = False
    supports_read: bool = False
    supports_restore: bool = False
    allowed_values: Tuple[str, ...] = ()
    min_os_build: int = 17763
    caution_note: str = ""


@dataclass(frozen=True)
class DirectCapabilitySpec:
    """Metadata for a strictly typed, allowlisted Windows preference adapter."""

    id: str
    title: str
    scope: str
    risk_tier: RiskTier
    allowed_values: Tuple[str, ...]
    ms_settings_uri: str
    min_os_build: int = 17763
    caution_note: str = ""


@dataclass(frozen=True)
class PolicyDecision:
    """Result of evaluating a setting operation against SettingsSafetyPolicy."""

    allowed: bool
    requires_confirmation: bool
    handoff_only: bool
    risk_tier: RiskTier
    reason: str
    uri: str = ""
    warnings: Tuple[str, ...] = field(default_factory=tuple)
