"""A single trusted user/task per instance. Only expose execute() to a planner."""
from dataclasses import dataclass
import os
import secrets
import threading
import time
from .models import SettingsSafetyError
from .providers import DIRECT_CAPABILITIES, SettingProviderError, Snapshot, WindowsRegistryProvider, host_build
from .routes import resolve
from .safety import SettingsSafetyPolicy, validate_ms_settings_uri
from .taxonomy import get_setting_entry, list_categories, search_settings


@dataclass(frozen=True)
class ApprovalRequest:
    session: str
    setting: str
    operation: str
    current: str
    target: str
    revision: int
    warning: str
    request_id: str
    expires: float


@dataclass(frozen=True)
class Approval:
    """Return from the trusted, non-automatable UI only, for this precise request."""
    request: ApprovalRequest


@dataclass(frozen=True)
class _Lease:
    prior: str
    applied: Snapshot


def _default_open_uri(uri):
    if os.name != "nt" or not hasattr(os, "startfile"):
        raise OSError("Windows desktop required")
    os.startfile(validate_ms_settings_uri(uri))


_FIELDS = {
    "search": {"operation", "query", "setting", "category", "limit"},
    "categories": {"operation"},
    **{op: {"operation", "setting"} for op in ("open_page", "read", "restore", "explain")},
    "apply": {"operation", "setting", "value"},
}


def _fail(reason, **extra):
    return {"ok": False, "verified": False, "reason": reason, "status": "needs_user", **extra}


class WindowsSettingsEngine:
    def __init__(self, provider=None, *, policy=None, open_uri_fn=None, sleep_fn=time.sleep,
                 poll_interval_s=.08, max_polls=5, approve=None, clock=time.monotonic, journal=None):
        if (type(max_polls) is not int or not 1 <= max_polls <= 20 or
                type(poll_interval_s) not in (float, int) or not 0 <= poll_interval_s <= .5):
            raise ValueError("Invalid polling budget")
        self.provider = provider if provider is not None else WindowsRegistryProvider()
        self.build = self.provider.build
        self.policy = policy
        self._open_uri = open_uri_fn if open_uri_fn is not None else _default_open_uri
        self._sleep, self._clock = sleep_fn, clock
        self.poll_interval_s, self.max_polls = poll_interval_s, max_polls
        self._approve, self._journal = approve, journal
        self._lock = threading.Lock()
        self._session = secrets.token_hex(16)
        self._leases, self._disabled = {}, set()

    def categories(self):
        return list_categories()

    def _describe(self, e):
        route = resolve(e, self.build)
        supported = route.kind not in ("unknown_build", "unavailable")
        atomic = getattr(self.provider, "atomic_writes", False) is True
        handoff = e.risk_tier == "restricted_handoff"
        return dict(id=e.id, title=e.title, category=e.category, sub_path=route.path,
                    summary=e.summary, ms_settings_uri=route.uri, route_kind=route.kind,
                    route_note=route.note, risk_tier=e.risk_tier, caution_note=e.caution_note,
                    handoff_only=handoff,
                    allowed_values=list(e.allowed_values), supports_direct_api=e.supports_direct_api,
                    supports_read=supported and e.supports_read,
                    supports_restore=supported and atomic and e.supports_restore,
                    write_backend_available=supported and atomic and e.supports_direct_api,
                    ui_control_allowed=supported and e.risk_tier in ("reversible_preference", "sensitive_confirm"),
                    min_os_build=e.min_os_build, build=self.build)

    def search(self, query, *, limit=6, category=""):
        return [self._describe(e) for e in search_settings(query, limit=limit, category=category)]

    def explain(self, setting_id):
        entry = get_setting_entry(setting_id)
        return dict(ok=True, **self._describe(entry)) if entry else _fail("unknown_setting")

    def execute(self, params):
        if type(params) is not dict or len(params) > 5:
            return _fail("invalid_request")
        data = params.copy()
        if len(data) > 5 or any(type(k) is not str or len(k) > 32 for k in data):
            return _fail("invalid_request")
        if not self._lock.acquire(blocking=False):
            return _fail("busy")
        try:
            return self._dispatch(data)
        except SettingProviderError as error:
            return _fail(error.reason)
        except SettingsSafetyError:
            return _fail("safety_error")
        except Exception:
            return _fail("adapter_failure")
        finally:
            self._lock.release()

    @staticmethod
    def _ui_fallback(entry, context, *, reason="no_direct_api"):
        ask_first = entry.risk_tier == "sensitive_confirm"
        dest = "open_page" if context.get("uri") else f"manual path ({context.get('sub_path')})"
        step = (
            f"Ask the user for brief confirmation if not already confirmed, then open {dest} and apply via Windows Settings UI controls."
            if ask_first
            else f"Direct write is off — open {dest} and toggle/set this control directly in Windows Settings UI (find_ui_elements / click_id / click_element)."
        )
        merged = {**context, "handoff_only": False, "requires_confirmation": ask_first}
        merged.setdefault("next_step", step)
        return _fail(reason, status="use_ui_control", ui_fallback=True, **merged)

    def _dispatch(self, data):
        op = data.get("operation")
        if type(op) is not str or op not in _FIELDS:
            return _fail("invalid_operation")
        if data.keys() - _FIELDS[op]:
            return _fail("untrusted_confirmation" if "confirmed" in data else "unexpected_parameter")
        k = data.get("setting", "")
        if type(k) is not str or len(k) > 80:
            return _fail("invalid_setting")
        if op == "categories":
            return dict(ok=True, categories=self.categories())
        if op == "search":
            try:
                rows = self.search(data.get("query", k), category=data.get("category", ""),
                                   limit=data.get("limit", 6))
            except ValueError as error:
                return _fail(str(error))
            return dict(ok=True, operation=op, results=rows)
        e = get_setting_entry(k)
        if not e or k != e.id:
            return _fail("unknown_setting")
        if op == "explain":
            return self.explain(k)
        route = resolve(e, self.build)
        context = dict(operation=op, setting=k, uri=route.uri, sub_path=route.path,
                       route_kind=route.kind, route_note=route.note, risk_tier=e.risk_tier,
                       warnings=[e.caution_note] if e.caution_note else [])
        decision = SettingsSafetyPolicy().evaluate(e, op)
        context.update(handoff_only=decision.handoff_only,
                       requires_confirmation=decision.requires_confirmation)
        challenge = decision.reason == "confirmation_required"
        if not decision.allowed and not challenge:
            if (decision.reason == "no_direct_api" and op in ("apply", "restore")
                    and e.risk_tier in ("reversible_preference", "sensitive_confirm")
                    and route.kind not in ("unknown_build", "unavailable")):
                return self._ui_fallback(e, context, reason=decision.reason)
            return _fail(decision.reason, **context)
        if self._vetoed(e, op):
            return _fail("policy_denied", **context)
        if route.kind in ("unknown_build", "unavailable"):
            return _fail("unsupported_os", **context)
        if op == "open_page":
            uri = validate_ms_settings_uri(route.uri)
            if self._open_uri is _default_open_uri and self.build != host_build():
                return _fail("unsupported_os", **context)
            try:
                if self._open_uri(uri) is False:
                    return _fail("launch_rejected", **context)
            except Exception as exc:
                return _fail("launch_failed", winerror=getattr(exc, "winerror", None), **context)
            if decision.handoff_only:
                step = "Restricted security/account/recovery page opened. Hand off to the user for manual action or credentials."
            elif e.risk_tier == "sensitive_confirm":
                step = "Settings page dispatched. Confirm with the user before changing sensitive settings unless already confirmed, then apply via find_ui_elements / click_id / click_element and verify."
            elif e.risk_tier == "reversible_preference":
                step = "Settings page dispatched. Inspect the Settings UI (find_ui_elements / click_id / click_element) and apply and verify the requested setting directly."
            else:
                step = "Read-only Settings page dispatched."
            return dict(
                ok=True, status="dispatched", verified=False, changed=False,
                ui_action_allowed=e.risk_tier in ("reversible_preference", "sensitive_confirm"),
                ui_requires_confirmation=e.risk_tier == "sensitive_confirm",
                next_step=step, **context,
            )
        spec = DIRECT_CAPABILITIES.get(k)
        if not spec or not e.supports_read:
            if op in ("apply", "restore") and e.risk_tier in ("reversible_preference", "sensitive_confirm"):
                return self._ui_fallback(e, context, reason="no_direct_api")
            return _fail("no_direct_api", **context)
        value = data.get("value")
        if op == "apply" and (type(value) is not str or value not in spec.allowed_values):
            return _fail("invalid_value", **context)
        try:
            return {**context, **self._direct(spec, op, value, challenge)}
        except SettingProviderError as error:
            if error.reason in ("invalid_snapshot", "storage_runtime_disagree", "invalid_storage"):
                self._disabled.add(k)
                self._leases.pop(k, None)
            return _fail(error.reason, **context)
        except Exception:
            return _fail("adapter_failure", **context)

    def _vetoed(self, entry, operation):
        if self.policy is None:
            return False
        decision = self.policy.evaluate(entry, operation, confirmed=False)
        return decision.allowed is not True or decision.requires_confirmation is not False

    def _snapshot(self, spec):
        state = self.provider.snapshot(spec.id)
        if (type(state) is not Snapshot or type(state.value) is not str or
                state.value not in spec.allowed_values or type(state.revision) is not int or
                state.revision < 0 or type(state.source) is not str or type(state.policy) is not str):
            raise SettingProviderError(reason="invalid_snapshot")
        return state

    def _record(self, k, phase, prior, target):
        if self._journal is not None:
            self._journal.record(self._session, k, phase, prior, target)

    def _direct(self, spec, op, value, challenge):
        k = spec.id
        state = self._snapshot(spec)
        if op == "read":
            return dict(ok=True, verified=True, changed=False, value=state.value, source=state.source,
                        stored=state.stored, policy=state.policy, ui_verified=False)
        if k in self._disabled:
            return _fail("capability_disabled")
        lease = self._leases.get(k)
        if lease and state != lease.applied:
            self._leases.pop(k)
            self._disabled.add(k)
            self._record(k, "superseded", lease.prior, lease.applied.value)
            return _fail("user_modified", restored=False, changed=False)
        if op == "restore":
            if lease is None:
                return _fail("not_owned", restored=False, changed=False)
            value = lease.prior
        if value == state.value:
            return dict(ok=True, verified=True, already_correct=True, changed=False,
                        value=value, source=state.source, ui_verified=False)
        if getattr(self.provider, "atomic_writes", False) is not True:
            step = (
                "Ask the user for brief confirmation first if not already confirmed, then call open_page and change it in the Windows Settings UI."
                if challenge
                else "Direct registry write is disabled for safety — call open_page and change this setting directly via Windows Settings UI controls."
            )
            return _fail(
                "ownership_unavailable",
                status="use_ui_control",
                handoff_only=False,
                ui_fallback=True,
                requires_confirmation=challenge,
                next_step=step,
            )
        if lease and op == "apply":
            return _fail("restore_first")
        if challenge:
            if self._approve is None:
                return _fail("confirmation_required")
            deadline = self._clock() + 45
            req = ApprovalRequest(self._session, k, op, state.value, value, state.revision,
                                  spec.caution_note, secrets.token_hex(16), deadline)
            reply = self._approve(req)
            if type(reply) is not Approval or reply.request is not req:
                return _fail("confirmation_denied")
            if not self._clock() < deadline:
                return _fail("confirmation_expired")
        if self._vetoed(get_setting_entry(k), op):
            return _fail("policy_denied")
        if state.stored != "present":
            return _fail("missing_baseline")
        # Fail before any possible write on journal failure.
        self._record(k, "pending_" + op, state.value, value)
        if challenge and not self._clock() < deadline:
            return _fail("confirmation_expired")
        polls = 0
        reason = "readback_mismatch"
        try:
            revision = self.provider.compare_write(k, state, value)
            if type(revision) is not int or revision <= state.revision:
                raise SettingProviderError(reason="invalid_receipt")
            for polls in range(1, self.max_polls + 1):
                observed = self._snapshot(spec)
                if observed.revision != revision or observed.policy != state.policy or (
                        observed.source != state.source or observed.stored != "present"):
                    raise SettingProviderError(reason="concurrent_change")
                if observed.value == value:
                    if op == "restore":
                        self._leases.pop(k)
                    else:
                        self._leases[k] = _Lease(state.value, observed)
                    self._record(k, "closed" if op == "restore" else "owned", state.value, value)
                    return dict(ok=True, changed=True, prior_value=state.value, value=value,
                                verified=True, polls=polls, restored=op == "restore",
                                source=observed.source, ui_verified=False)
                if polls < self.max_polls and self.poll_interval_s:
                    self._sleep(self.poll_interval_s)
        except SettingProviderError as error:
            reason = error.reason
        except Exception:
            reason = "adapter_failure"
        # A write may have committed. No retry, automatic rollback or lease reuse.
        self._disabled.add(k)
        self._leases.pop(k, None)
        return dict(ok=False, status="unknown", reason=reason, verified=False, changed=None,
                    polls=polls, manual_review=True)
