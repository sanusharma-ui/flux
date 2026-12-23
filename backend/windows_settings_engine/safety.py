"""Non-overridable baseline. An injected policy can only add a veto."""
import re
from .models import PolicyDecision, SettingsSafetyError
from .routes import ALLOWED_URIS
from .taxonomy import get_setting_entry

_PATTERN = re.compile(r"ms-settings:[a-z0-9][a-z0-9-]{0,63}", re.ASCII)
_TIERS = ("safe_read", "reversible_preference", "sensitive_confirm", "restricted_handoff")


def validate_ms_settings_uri(uri):
    if type(uri) is not str or not _PATTERN.fullmatch(uri) or uri not in ALLOWED_URIS:
        raise SettingsSafetyError("Unapproved Settings URI")
    return uri


class SettingsSafetyPolicy:
    def evaluate(self, entry, operation, *, confirmed=False):
        # Compatibility only. No caller-supplied value can discharge a challenge.
        tier = entry.risk_tier
        if tier not in _TIERS or get_setting_entry(entry.id) is not entry:
            raise SettingsSafetyError("Unrecognized setting")
        uri = validate_ms_settings_uri(entry.ms_settings_uri) if entry.ms_settings_uri else ""
        handoff = tier == "restricted_handoff"

        def decision(allowed, reason, prompt=False):
            return PolicyDecision(allowed, prompt, handoff, tier, reason,
                                  uri, (entry.caution_note,) if entry.caution_note else ())

        if operation in ("explain", "search"):
            return decision(True, "metadata")
        if operation == "open_page":
            return decision(bool(uri), "navigation" if uri else "manual_path")
        if operation not in ("read", "apply", "restore"):
            return decision(False, "invalid_operation")
        if handoff:
            return decision(False, "restricted_handoff")
        if operation == "read":
            return decision(entry.supports_read, "read" if entry.supports_read else "no_direct_api")
        if tier == "safe_read":
            return decision(False, "read_only")
        if not entry.supports_direct_api or (operation == "restore" and not entry.supports_restore):
            return decision(False, "no_direct_api")
        if tier == "sensitive_confirm":
            return decision(False, "confirmation_required", True)
        return decision(True, "eligible")
