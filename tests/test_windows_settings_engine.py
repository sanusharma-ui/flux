"""Tests for standalone Windows Settings Engine and FLUX integration.

No real Windows registry or Win32 writes are performed; all OS boundaries are mocked.
"""

from __future__ import annotations

import ast
import ctypes
from dataclasses import replace
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

from backend.ai.outcomes import ActionOutcome
from backend.control.task_state import TaskState
from backend.os_control.executor import OSExecutor, SafetyGuard, WINDOWS_SETTINGS_TOOL
import backend.windows_settings_engine as w
from backend.windows_settings_engine import native, providers as p, routes as rt

APP = "apps_theme"
CLIP = "clipboard_history"
ID = w.get_setting_entry
DARK = dict(operation="apply", setting=APP, value="dark")
CHANGE = dict(operation="apply", setting=CLIP, value="on")


def _run(engine, op="read", k=APP, **more):
    return engine.execute(dict(operation=op, setting=k, **more))


def _engine(provider=None, **kw):
    if provider is None:
        provider = w.FakeSettingsProvider()
    kw.setdefault("open_uri_fn", lambda uri: None)
    kw.setdefault("sleep_fn", lambda _: None)
    return w.WindowsSettingsEngine(provider, **kw)


class _FakeHandle:
    def __init__(self, entries):
        self.entries = entries

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeReg:
    HKEY_LOCAL_MACHINE, HKEY_CURRENT_USER = "machine", "user"
    KEY_QUERY_VALUE, KEY_WOW64_64KEY = 1, 256
    REG_DWORD, REG_SZ = 4, 1

    def __init__(self):
        self.nodes = {}

    def add(self, root, key, name, value, kind=4):
        self.nodes.setdefault((root, key), {})[name] = value, kind

    def preference(self, k, raw, kind=4):
        path, name, *_ = p._BINDINGS[k]
        self.add("user", path, name, raw, kind)
        return self

    def OpenKey(self, root, key, _, access):
        if access != 257:
            raise AssertionError("unexpected access")
        if (root, key) not in self.nodes:
            raise FileNotFoundError()
        node = self.nodes[root, key]
        if isinstance(node, Exception):
            raise node
        return _FakeHandle(node)

    def QueryValueEx(self, handle, name):
        if name not in handle.entries:
            raise FileNotFoundError()
        return handle.entries[name]


class CatalogAndRoutesTests(unittest.TestCase):
    def test_package_has_zero_internal_coupling_and_closed_imports(self):
        pkg_dir = Path(__file__).resolve().parents[1] / "backend" / "windows_settings_engine"
        permitted = set(
            "ctypes dataclasses difflib os re secrets sqlite3 sys threading time types "
            "typing unicodedata contextlib __future__ winreg".split()
        )
        forbidden_flux = (
            "backend.os_control",
            "backend.ai",
            "backend.browser_engine",
            "backend.voiceEngine",
            "backend.services",
        )
        for py_file in pkg_dir.glob("*.py"):
            src = py_file.read_text(encoding="utf-8")
            for forbidden in forbidden_flux:
                self.assertNotIn(forbidden, src, f"{py_file.name} should not import {forbidden}")
            for node in ast.walk(ast.parse(src)):
                if isinstance(node, ast.Import):
                    self.assertTrue(all(a.name in permitted for a in node.names), py_file.name)
                if isinstance(node, ast.ImportFrom) and not node.level:
                    self.assertIn(node.module, permitted, py_file.name)
                if isinstance(node, ast.Attribute):
                    self.assertNotIn(node.attr, {"SetValueEx", "CreateKey", "DeleteValue", "system", "popen", "execv"})
                if isinstance(node, ast.Name):
                    self.assertNotIn(node.id, {"exec", "eval", "__import__"})

    def test_catalog_counts_and_all_build_destinations(self):
        self.assertEqual(len(w.SETTINGS_TAXONOMY), 156)
        self.assertEqual(len(rt.ALLOWED_URIS), 122)
        self.assertEqual(len(w.DIRECT_CAPABILITIES), 8)
        tier_counts = {}
        for entry in w.SETTINGS_TAXONOMY:
            tier_counts[entry.risk_tier] = tier_counts.get(entry.risk_tier, 0) + 1
        self.assertEqual(
            tier_counts,
            {
                "safe_read": 13,
                "reversible_preference": 62,
                "sensitive_confirm": 53,
                "restricted_handoff": 28,
            },
        )
        used = set()
        for build in rt.BUILDS:
            for e in w.SETTINGS_TAXONOMY:
                route = rt.resolve(e, build)
                if route.uri:
                    self.assertEqual(w.validate_ms_settings_uri(route.uri), route.uri)
                    self.assertTrue(route.path)
                    used.add(route.uri)
                else:
                    self.assertIn(route.kind, ("manual", "unavailable"))
        self.assertEqual(used, rt.ALLOWED_URIS)

    def test_uri_closed_allowlist(self):
        for value in (
            None, 42, "ms-settings:fake", "ms-settings:display ", "\tms-settings:sound",
            "ms-settings:display\n", "MS-SETTINGS:DISPLAY", "ms-settings:display?x",
            "ms-settings:unknown-page", "ms-settings:display#part", "ms-settings:display%20",
            "ms-settings:display\x00", "ms-settings:display/..", "ms-settings:windowsupdate-action",
            "ms-settings:signinoptions-launchpinenrollment", "https://example.org", "ms-settings:",
            "cmd:calc", "powershell:whoami", "javascript:alert(1)",
        ):
            with self.assertRaises(w.SettingsSafetyError):
                w.validate_ms_settings_uri(value)

    def test_ids_and_policy_boundaries_frozen(self):
        with self.assertRaises(TypeError):
            w.TAXONOMY_BY_ID["new"] = ID(APP)
        with self.assertRaises(TypeError):
            w.DIRECT_CAPABILITIES["new"] = None
        with self.assertRaises(w.SettingsSafetyError):
            w.SettingsSafetyPolicy().evaluate(replace(ID("recovery"), risk_tier="safe_read"), "apply")

    def test_navigate_all_builds(self):
        received = []
        for b in rt.BUILDS:
            eng = _engine(w.FakeSettingsProvider(build=b), open_uri_fn=received.append)
            for entry in w.SETTINGS_TAXONOMY:
                received.clear()
                route = rt.resolve(entry, b)
                response = _run(eng, "open_page", entry.id)
                self.assertIs(response["ok"], bool(route.uri), entry.id)
                self.assertFalse(response["verified"])
                self.assertEqual(received, [route.uri] if route.uri else [])

    def test_release_specific_routes(self):
        cases = [
            ("cameras", 19045, ""), ("cameras", 22000, "camera"),
            ("system_theme", 17763, ""), ("advanced_display", 19045, "display-advanced"),
            ("advanced_display", 22621, "display"), ("storage_sense", 26200, "storagepolicies"),
            ("storage_sense", 17763, "storagesense"), ("privacy_diagnostics", 17763, "privacy-feedback"),
            ("data_usage", 26100, "network-status"), ("hearing_devices", 22631, ""),
            ("hearing_devices", 26100, "easeofaccess-hearingaids"), ("sudo", 22631, ""),
            ("sudo", 26100, "developers"), ("energy_saver", 26100, "powersleep"),
            ("voice_access", 22000, ""), ("voice_access", 22621, "easeofaccess-speechrecognition"),
            ("background_apps", 19045, "privacy-backgroundapps"),
            ("background_apps", 22631, "appsfeatures"), ("energy_recommendations", 22621, "powersleep"),
            ("recall", 26100, "privacy"), ("dns_https", 19045, ""),
            ("show_hidden_files", 26200, ""), ("show_file_extensions", 17763, ""),
        ]
        for k, b, expected in cases:
            route = rt.resolve(ID(k), b)
            self.assertEqual(route.uri, "ms-settings:" + expected if expected else "", k)
        self.assertIn("Advanced", rt.resolve(ID("developers"), 26200).path)
        self.assertNotIn("Advanced", rt.resolve(ID("developers"), 26100).path)

    def test_unknown_build_blocks_read_and_open_but_allows_explain(self):
        for build in (0, 17762, 20348, 26099, 99999):
            eng = _engine(w.FakeSettingsProvider(build=build))
            self.assertFalse(_run(eng)["ok"])
            self.assertFalse(_run(eng, "open_page")["ok"])
            self.assertTrue(_run(eng, "explain")["ok"])

    def test_multilingual_typo_and_hinglish_search(self):
        eng = _engine()
        for q, expected in [
            ("आवाज़", "master_volume"),
            ("awaz badhao", "master_volume"),
            ("ब्राइटनेस बढ़ाओ", "brightness"),
            ("brighntess", "brightness"),
            ("bluetooh", "bluetooth"),
            ("pin", "sign_in_options"),
            ("wi-fi", "wifi"),
            ("dark mode karo", APP),
            ("chhupi files", "show_hidden_files"),
            ("memory integrity", "core_isolation"),
        ]:
            self.assertEqual(eng.search(q)[0]["id"], expected, q)
        self.assertEqual(eng.search("pin", category="time"), [])
        self.assertEqual(_run(eng, "apply", "bluetooh", value="on")["reason"], "unknown_setting")

    def test_request_schema_validation(self):
        eng = _engine()
        for lim in (0, -1, False, True, "3", [], {}, 1.2, None, 26, 10**100):
            self.assertEqual(_run(eng, "search", limit=lim)["reason"], "invalid_limit")
        for d in (
            None, True, 1, [], {}, {"operation": []}, {1: "x"},
            dict(DARK, uri="ms-settings:sound"), dict(DARK, value=[]),
            dict(operation="search", query="a" * 257), dict(operation="search", query={}),
            dict(operation="apply", setting="apps_theme ", value="dark"),
        ):
            self.assertFalse(eng.execute(d)["ok"])
        self.assertEqual(eng.provider.write_count(APP), 0)
        self.assertEqual(len(eng.execute(dict(operation="search", limit=25))["results"]), 25)


class SafetyAndApprovalTests(unittest.TestCase):
    def test_tiers_and_accounts_restricted(self):
        policy = w.SettingsSafetyPolicy()
        eng = _engine(approve=lambda _: self.fail("no approval should be solicited"))
        for row in w.SETTINGS_TAXONOMY:
            if row.risk_tier in ("restricted_handoff", "safe_read"):
                for op in ("apply", "restore"):
                    self.assertFalse(policy.evaluate(row, op, confirmed=True).allowed)
                    self.assertFalse(_run(eng, op, row.id)["ok"])
            if row.risk_tier == "restricted_handoff":
                self.assertFalse(_run(eng, "read", row.id)["ok"])
                self.assertTrue(_run(eng, "open_page", row.id)["handoff_only"])
            if row.category == "Accounts":
                self.assertEqual(row.risk_tier, "restricted_handoff")
        self.assertFalse(policy.evaluate(ID(CLIP), "apply", confirmed=True).allowed)

    def test_planner_injected_confirmation_rejected(self):
        eng = _engine()
        for name in ("confirmed", "approval", "token", "actor", "lease", "request_id"):
            res = eng.execute(dict(CHANGE, **{name: True}))
            self.assertFalse(res["ok"])
            if name == "confirmed":
                self.assertEqual(res["reason"], "untrusted_confirmation")
        self.assertEqual(eng.execute(CHANGE)["reason"], "confirmation_required")
        self.assertEqual(eng.provider.write_count(CLIP), 0)

    def test_forged_approval_replies_rejected(self):
        for answer in (lambda r: True, lambda r: w.Approval(replace(r)), lambda r: {"ok": True}):
            self.assertEqual(_engine(approve=answer).execute(CHANGE)["reason"], "confirmation_denied")

    def test_approval_replay_for_restore_rejected(self):
        approvals = []

        def prompt(req):
            approvals.append(w.Approval(req))
            return approvals[0]

        eng = _engine(approve=prompt)
        self.assertTrue(eng.execute(CHANGE)["ok"])
        self.assertEqual(_run(eng, "restore", CLIP)["reason"], "confirmation_denied")
        self.assertEqual([a.request.operation for a in approvals], ["apply", "restore"])
        self.assertEqual(approvals[1].request.target, "off")
        self.assertNotEqual(approvals[0].request.request_id, approvals[1].request.request_id)

    def test_approval_expiration_and_state_change_during_prompt(self):
        clock = iter([1, 46]).__next__
        eng = _engine(clock=clock, approve=lambda r: w.Approval(r))
        self.assertEqual(eng.execute(CHANGE)["reason"], "confirmation_expired")
        self.assertEqual(eng.provider.write_count(CLIP), 0)

        f = w.FakeSettingsProvider()

        def prompt(req):
            self.assertEqual(eng2.execute(CHANGE)["reason"], "busy")
            f.simulate_user_change(CLIP, "off")
            return w.Approval(req)

        eng2 = _engine(f, approve=prompt)
        self.assertEqual(eng2.execute(CHANGE)["reason"], "conflict")
        self.assertEqual(f.write_count(CLIP), 0)

    def test_host_policy_veto_and_non_upgrade(self):
        opened = []

        class Veto:
            def evaluate(self, *a, **kw):
                return replace(w.SettingsSafetyPolicy().evaluate(*a, **kw), allowed=False)

        eng = _engine(policy=Veto(), open_uri_fn=opened.append)
        self.assertEqual(_run(eng, "open_page")["reason"], "policy_denied")
        self.assertFalse(eng.execute(DARK)["ok"])
        self.assertFalse(opened)

        class Permit:
            def evaluate(self, *a, **kw):
                return w.PolicyDecision(True, False, False, "safe_read", "ok", "ms-settings:developers")

        opened2 = []
        eng2 = _engine(policy=Permit(), open_uri_fn=opened2.append)
        self.assertFalse(_run(eng2, "apply", "windows_security", value="off")["ok"])
        self.assertFalse(eng2.execute(CHANGE)["ok"])
        _run(eng2, "open_page")
        self.assertEqual(opened2, ["ms-settings:personalization-colors"])

    def test_launch_failure_sanitized(self):
        def boom(_uri):
            raise PermissionError("personal data")

        result = _run(_engine(open_uri_fn=boom), "open_page")
        self.assertEqual(result["reason"], "launch_failed")
        self.assertNotIn("personal data", str(result))
        self.assertEqual(_run(_engine(open_uri_fn=lambda _: False), "open_page")["reason"], "launch_rejected")

    def test_windows_registry_blocks_unconditional_writes(self):
        with patch.dict(os.environ, FLUX_SETTINGS_WRITE="1"):
            self.assertFalse(w.WindowsRegistryProvider().write_enabled)
            with self.assertRaises(w.SettingsSafetyError):
                w.WindowsRegistryProvider(write_enabled=True)
        with self.assertRaises(p.SettingProviderError):
            w.WindowsRegistryProvider().write(APP, "dark")
        f = w.FakeSettingsProvider()
        f.atomic_writes = False
        self.assertEqual(_engine(f).execute(DARK)["reason"], "ownership_unavailable")
        self.assertEqual(f.write_count(APP), 0)


class TransactionsAndJournalTests(unittest.TestCase):
    def test_all_direct_round_trips(self):
        for k, spec in w.DIRECT_CAPABILITIES.items():
            f = w.FakeSettingsProvider(propagation_reads=2)
            eng = _engine(f, approve=lambda r: w.Approval(r))
            old = f.read(k)
            target = next(v for v in spec.allowed_values if v != old)
            r = _run(eng, "apply", k, value=target)
            self.assertEqual(r["polls"], 3, k)
            self.assertTrue(_run(eng, "apply", k, value=target)["already_correct"])
            self.assertEqual(_run(eng, "apply", k, value=old)["reason"], "restore_first")
            self.assertTrue(_run(eng, "restore", k)["restored"])
            self.assertEqual(f.read(k), old)
            self.assertEqual(f.write_count(k), 2)

    def test_noop_user_change_aba_and_conflicts(self):
        eng = _engine()
        self.assertFalse(_run(eng, "apply", value="light")["changed"])
        self.assertEqual(_run(eng, "restore")["reason"], "not_owned")

        for sequence in [("light",), ("light", "dark"), ("dark",)]:
            f = w.FakeSettingsProvider()
            eng2 = _engine(f)
            eng2.execute(DARK)
            for value in sequence:
                f.simulate_user_change(APP, value)
            self.assertEqual(_run(eng2, "restore")["reason"], "user_modified")
            self.assertEqual(f.read(APP), sequence[-1])
            self.assertEqual(f.write_count(APP), 1)

        barrier = threading.Barrier(2, timeout=4)

        class Two(w.FakeSettingsProvider):
            def compare_write(self, k, old, new):
                barrier.wait()
                return super().compare_write(k, old, new)

        f2, results = Two(), []
        threads = [threading.Thread(target=lambda: results.append(_engine(f2).execute(DARK))) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(6)
        self.assertEqual(len(results), 2)
        self.assertEqual(sum(r["ok"] for r in results), 1)
        self.assertEqual(f2.write_count(APP), 1)

    def test_budget_postcommit_unknown_and_recovery_journal(self):
        times = []
        eng = _engine(w.FakeSettingsProvider(ignore_writes=True), sleep_fn=times.append, max_polls=4)
        self.assertEqual(eng.execute(DARK)["polls"], 4)
        self.assertEqual(len(times), 3)
        self.assertEqual(eng.execute(DARK)["reason"], "capability_disabled")
        for kw in ({"max_polls": 21}, {"max_polls": True}, {"poll_interval_s": float("nan")}, {"poll_interval_s": 1}):
            with self.assertRaises(ValueError):
                _engine(**kw)

        class Break(w.FakeSettingsProvider):
            def snapshot(self, k):
                if self.write_count(k) == 1:
                    raise OSError("unavailable")
                return super().snapshot(k)

        res = _engine(Break()).execute(DARK)
        self.assertEqual(res["status"], "unknown")
        self.assertIsNone(res["changed"])
        self.assertTrue(res["manual_review"])

        with tempfile.TemporaryDirectory() as d:
            f = w.FakeSettingsProvider()
            path = Path(d) / "recovery.db"
            j = w.RecoveryJournal(path)
            eng_j = _engine(f, journal=j)
            eng_j.execute(DARK)
            second = w.RecoveryJournal(path)
            self.assertEqual(second.review()[0][2], "owned")
            self.assertEqual(_run(_engine(f, journal=second), "restore")["reason"], "not_owned")
            self.assertTrue(_run(eng_j, "restore")["restored"])
            self.assertFalse(j.review())


class NativeRegistryAndWin32Tests(unittest.TestCase):
    def _reason(self, reg, setting, reason):
        with self.assertRaises(p.SettingProviderError) as ctx:
            p._observe(reg, setting)
        self.assertEqual(ctx.exception.reason, reason)

    def test_group_policy_scopes_and_corruption(self):
        reg = _FakeReg().preference("clipboard_history", 0)
        reg.add("user", p._SYSTEM, "AllowClipboardHistory", 0)
        self.assertEqual(p._observe(reg, "clipboard_history").value, "off")
        reg.add("machine", p._SYSTEM, "AllowClipboardHistory", 1)
        self.assertEqual(p._observe(reg, "clipboard_history").policy, "nonblocking_value")
        reg.add("machine", p._SYSTEM, "AllowClipboardHistory", 0)
        self._reason(reg, "clipboard_history", "policy_blocked")

        for root in ("user", "machine"):
            reg_dwm = _FakeReg()
            reg_dwm.add(root, p._DWM, "DisallowAnimations", 1)
            self._reason(reg_dwm, "reduce_animations", "policy_blocked")

        reg_cpl = _FakeReg()
        reg_cpl.add("user", p._CPL + r"\Explorer", "NoControlPanel", 1)
        for k in p.DIRECT_CAPABILITIES:
            self._reason(reg_cpl, k, "policy_blocked")

        reg_bad = _FakeReg().preference("clipboard_history", 1)
        reg_bad.add("machine", p._SYSTEM, "AllowClipboardHistory", "1", 1)
        self._reason(reg_bad, "clipboard_history", "policy_unknown")

    def test_missing_keys_encodings_and_runtime_disagree(self):
        for k in ("apps_theme", "system_theme", "transparency_effects", "clipboard_history", "game_mode"):
            reg = _FakeReg()
            self._reason(reg, k, "missing_key")
            reg.nodes["user", p._BINDINGS[k][0]] = {}
            self._reason(reg, k, "missing_value")

        with patch.object(native, "read_explorer", return_value="on"):
            self.assertEqual(p._observe(_FakeReg(), "show_file_extensions").source, "SHGetSettings")
            self._reason(_FakeReg().preference("show_file_extensions", 1), "show_file_extensions", "storage_runtime_disagree")
        with patch.object(native, "read_animations", return_value="off"):
            snap = p._observe(_FakeReg(), "reduce_animations")
            self.assertEqual((snap.value, snap.stored), ("off", "missing_key"))
            self._reason(_FakeReg().preference("reduce_animations", "1", 1), "reduce_animations", "storage_runtime_disagree")

    def test_native_spi_and_shgetsettings_mocks(self):
        with patch.object(ctypes, "WinDLL", create=True) as loader:
            def fake_spi(action, size, ptr, flags):
                self.assertEqual((action, size, ptr._obj.cbSize, flags), (0x48, 8, 8, 0))
                ptr._obj.iMinAnimate = 2
                return 1

            loader.return_value.SystemParametersInfoW.side_effect = fake_spi
            self.assertEqual(native.read_animations(), "on")
            self.assertEqual(loader.call_args.kwargs["winmode"], 0x800)

        with patch.object(ctypes, "WinDLL", create=True) as loader:
            def fake_sh(ptr, mask):
                self.assertIn(mask, (1, 2))
                ptr._obj.value = 2

            loader.return_value.SHGetSettings.side_effect = fake_sh
            self.assertEqual(native.read_explorer("show_file_extensions"), "on")
            self.assertEqual(native.read_explorer("show_hidden_files"), "off")


class FluxIntegrationTests(unittest.TestCase):
    def test_tool_schema_omits_confirmed_and_exposes_categories_and_limit(self):
        props = WINDOWS_SETTINGS_TOOL["parameters"]["properties"]
        self.assertNotIn("confirmed", props)
        self.assertIn("categories", props["operation"]["enum"])
        self.assertIn("limit", props)

    def test_executor_dispatches_search_and_blocks_confirmed_injection(self):
        ctrl = MagicMock()
        ctrl.safety = SafetyGuard(mouse_takeover_enabled=False)
        executor = OSExecutor(controller=ctrl, safety=ctrl.safety)

        found = executor.execute("windows_settings", {"operation": "search", "query": "awaz badhao", "limit": 2})
        self.assertTrue(found["ok"])
        self.assertEqual(found["results"][0]["id"], "master_volume")

        rejected = executor.execute(
            "windows_settings",
            {"operation": "apply", "setting": "clipboard_history", "value": "on", "confirmed": True},
        )
        self.assertFalse(rejected["ok"])
        self.assertEqual(rejected["reason"], "untrusted_confirmation")

    def test_task_state_and_action_outcome_honor_windows_settings(self):
        state = TaskState.start("check display setting")
        state.record_outstanding("click", "click@100,100", needs_reconciliation=True)
        self.assertTrue(state.allows_call_during_reconciliation("windows_settings", {"operation": "search", "query": "display"}))
        self.assertTrue(state.allows_call_during_reconciliation("windows_settings", {"operation": "read", "setting": "apps_theme"}))
        self.assertFalse(state.allows_call_during_reconciliation("windows_settings", {"operation": "open_page", "setting": "display"}))
        self.assertFalse(state.allows_call_during_reconciliation("windows_settings", {"operation": "apply", "setting": "apps_theme"}))

        opened = {"ok": True, "status": "dispatched", "verified": False}
        out_open = ActionOutcome.record("windows_settings", opened, mode="vision", attempt_id=1)
        self.assertEqual(out_open.effect, "unknown")

        blocked = {"ok": False, "reason": "ownership_unavailable", "ui_fallback": True}
        out_block = ActionOutcome.record("windows_settings", blocked, mode="vision", attempt_id=2)
        self.assertEqual(out_block.reason, "ownership_unavailable")

    def test_ui_fallback_for_non_restricted_and_ask_user_for_sensitive(self):
        from backend.ai.live_session import GeminiLiveSession
        from backend.ai.router import HybridRouter
        from backend.os_control.settings import SETTING_RULE

        fake = w.FakeSettingsProvider()
        fake.atomic_writes = False
        eng = _engine(fake)

        # Direct-write-disabled reversible setting must direct UI automation, NOT handoff_only=True
        app_res = eng.execute(DARK)
        self.assertFalse(app_res["ok"])
        self.assertEqual(app_res["reason"], "ownership_unavailable")
        self.assertEqual(app_res["status"], "use_ui_control")
        self.assertFalse(app_res["handoff_only"])
        self.assertTrue(app_res["ui_fallback"])

        # Non-direct reversible & sensitive settings must also allow open_page + UI control, never handoff_only
        nl_apply = _run(eng, "apply", "night_light", value="on")
        self.assertEqual(nl_apply["reason"], "no_direct_api")
        self.assertEqual(nl_apply["status"], "use_ui_control")
        self.assertFalse(nl_apply["handoff_only"])
        self.assertFalse(nl_apply["requires_confirmation"])

        bt_apply = _run(eng, "apply", "bluetooth", value="off")
        self.assertEqual(bt_apply["status"], "use_ui_control")
        self.assertFalse(bt_apply["handoff_only"])
        self.assertTrue(bt_apply["requires_confirmation"])

        nl_open = _run(eng, "open_page", "night_light")
        self.assertTrue(nl_open["ok"])
        self.assertFalse(nl_open["handoff_only"])
        self.assertTrue(nl_open["ui_action_allowed"])
        self.assertFalse(nl_open["ui_requires_confirmation"])

        bt_open = _run(eng, "open_page", "bluetooth")
        self.assertTrue(bt_open["ok"])
        self.assertFalse(bt_open["handoff_only"])
        self.assertTrue(bt_open["ui_action_allowed"])
        self.assertTrue(bt_open["ui_requires_confirmation"])

        sec_open = _run(eng, "open_page", "windows_security")
        self.assertTrue(sec_open["ok"])
        self.assertTrue(sec_open["handoff_only"])
        self.assertFalse(sec_open["ui_action_allowed"])

        # Prompts and Live Voice Mode settle timing support open_page -> UI click -> ask_user for sensitive
        self.assertIn("open_page", WINDOWS_SETTINGS_TOOL["description"])
        self.assertIn("ask_user", SETTING_RULE)
        live = GeminiLiveSession(os_executor=MagicMock(), safety=SafetyGuard(confirm_sensitive=True), audio_enabled=False, video_enabled=False)
        self.assertEqual(live._post_action_settle_delay("windows_settings"), 0.0)
        self.assertEqual(live._post_action_settle_delay("open_url"), live._POST_ACTION_SETTLE_APP_SEC)
        self.assertIn("sensitive_confirm", live._build_system_instruction())

        # Router handles Hinglish/English toggle imperatives cleanly without matching explanations
        groq = MagicMock()
        groq.api_key = "gsk_test"
        groq.ask.return_value = '{"mode":"chat"}'
        router = HybridRouter(groq)
        for cmd in ("night light chalu karo", "bluetooth band karo", "turn on dark mode"):
            self.assertEqual(router.classify(cmd, has_gemini=True, has_groq=True), "pc_control", cmd)
        self.assertEqual(router.classify("How to enable dark mode?", has_gemini=True, has_groq=True), "chat")


if __name__ == "__main__":
    unittest.main()
