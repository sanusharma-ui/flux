"""Phase 4 regression and acceptance tests: safe Windows and desktop-app settings with read-back."""

from types import SimpleNamespace
import unittest
from unittest.mock import ANY, MagicMock, patch

from PIL import Image

from backend.ai.live_session import GeminiLiveSession
from backend.ai.outcomes import ActionOutcome
from backend.ai.vision_engine import VisionControlEngine
from backend.knowledge.playbooks import format_playbook_hints
from backend.os_control import (
    GroundedElement,
    GroundingSnapshot,
    OSExecutor,
    SafetyGuard,
    ScreenCapture,
    ScreenGrounder,
    UIAutomationInspector,
    WindowsController,
)
from backend.os_control.settings import (
    FakeSettingProvider,
    SettingsController,
    UiaSettingAdapter,
    WindowsPersonalizeProvider,
)


class Phase4CapabilityCatalogTests(unittest.TestCase):
    def test_already_correct_performs_zero_writes_and_restore_is_noop(self):
        provider = FakeSettingProvider(initial={"apps_theme": "dark"})
        settings = SettingsController(provider=provider)

        res = settings.execute(
            {"operation": "apply", "setting": "apps_theme", "scope": "windows_apps", "value": "dark"}
        )
        self.assertTrue(res["ok"])
        self.assertTrue(res["verified"])
        self.assertTrue(res["already_correct"])
        self.assertFalse(res["changed"])
        self.assertEqual(res["value"], "dark")
        self.assertEqual(provider.write_count("apps_theme"), 0)

        restored = settings.execute({"operation": "restore", "setting": "apps_theme", "scope": "windows_apps"})
        self.assertTrue(restored["ok"])
        self.assertFalse(restored["restored"])
        self.assertEqual(provider.write_count("apps_theme"), 0)
        self.assertEqual(provider.read_independent("apps_theme"), "dark")

    def test_changed_applies_once_verifies_and_restores_independently(self):
        provider = FakeSettingProvider(initial={"apps_theme": "light", "unrelated_pref": "keep_me"})
        settings = SettingsController(provider=provider)

        res = settings.execute(
            {"operation": "apply", "setting": "apps_theme", "scope": "windows_apps", "value": "dark"}
        )
        self.assertTrue(res["ok"])
        self.assertTrue(res["verified"])
        self.assertFalse(res["already_correct"])
        self.assertTrue(res["changed"])
        self.assertEqual(res["prior_value"], "light")
        self.assertEqual(res["value"], "dark")
        self.assertEqual(provider.write_count("apps_theme"), 1)
        self.assertEqual(provider.read_independent("apps_theme"), "dark")
        self.assertEqual(provider.read_independent("unrelated_pref"), "keep_me")

        restored = settings.execute({"operation": "restore", "setting": "apps_theme", "scope": "windows_apps"})
        self.assertTrue(restored["ok"])
        self.assertTrue(restored["restored"])
        self.assertTrue(restored["verified"])
        self.assertEqual(restored["value"], "light")
        self.assertEqual(provider.read_independent("apps_theme"), "light")
        self.assertEqual(provider.read_independent("unrelated_pref"), "keep_me")

    def test_restore_preserves_user_change_made_during_task(self):
        provider = FakeSettingProvider(initial={"apps_theme": "light"})
        settings = SettingsController(provider=provider)

        applied = settings.execute(
            {"operation": "apply", "setting": "apps_theme", "scope": "windows_apps", "value": "dark"}
        )
        self.assertTrue(applied["ok"])
        self.assertEqual(provider.write_count("apps_theme"), 1)

        # Simulate the user manually changing the preference during the task.
        provider.simulate_user_change("apps_theme", "light")
        # User later sets custom/light; even if we test external modification to another state or generation:
        restored = settings.execute({"operation": "restore", "setting": "apps_theme", "scope": "windows_apps"})
        self.assertTrue(restored["ok"])
        self.assertFalse(restored["restored"])
        self.assertEqual(restored["reason"], "user_modified")
        self.assertEqual(provider.write_count("apps_theme"), 1)
        self.assertEqual(provider.read_independent("apps_theme"), "light")

    def test_delayed_readback_waits_for_propagation_without_second_write(self):
        provider = FakeSettingProvider(initial={"apps_theme": "light"}, propagation_reads=2)
        settings = SettingsController(provider=provider, poll_interval_s=0.0, max_polls=4)

        res = settings.execute(
            {"operation": "apply", "setting": "apps_theme", "scope": "windows_apps", "value": "dark"}
        )
        self.assertTrue(res["ok"])
        self.assertTrue(res["verified"])
        self.assertTrue(res["changed"])
        self.assertEqual(res["value"], "dark")
        self.assertEqual(provider.write_count("apps_theme"), 1)
        self.assertGreaterEqual(res["polls"], 3)

    def test_readback_mismatch_never_claims_success_and_disables_capability(self):
        provider = FakeSettingProvider(initial={"apps_theme": "light"}, ignore_writes=True)
        settings = SettingsController(provider=provider, poll_interval_s=0.0, max_polls=3)

        res = settings.execute(
            {"operation": "apply", "setting": "apps_theme", "scope": "windows_apps", "value": "dark"}
        )
        self.assertFalse(res["ok"])
        self.assertFalse(res["verified"])
        self.assertEqual(res["reason"], "readback_mismatch")
        self.assertFalse(settings.is_capability_enabled("apps_theme"))

        # Subsequent call fails closed because read-back proved unreliable.
        retry = settings.execute(
            {"operation": "read", "setting": "apps_theme", "scope": "windows_apps"}
        )
        self.assertFalse(retry["ok"])
        self.assertEqual(retry["reason"], "capability_disabled")

    def test_access_denied_policy_block_and_ambiguous_scope_become_clear_handoffs(self):
        denied_provider = FakeSettingProvider(initial={"apps_theme": "light"}, access_denied=True)
        denied_settings = SettingsController(provider=denied_provider)
        denied = denied_settings.execute(
            {"operation": "apply", "setting": "apps_theme", "scope": "windows_apps", "value": "dark"}
        )
        self.assertFalse(denied["ok"])
        self.assertEqual(denied["status"], "needs_user")
        self.assertEqual(denied["reason"], "access_denied")
        self.assertEqual(denied_provider.write_count("apps_theme"), 0)

        policy_provider = FakeSettingProvider(initial={"apps_theme": "light"}, policy_blocked=True)
        policy_settings = SettingsController(provider=policy_provider)
        blocked = policy_settings.execute(
            {"operation": "apply", "setting": "apps_theme", "scope": "windows_apps", "value": "dark"}
        )
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["status"], "needs_user")
        self.assertEqual(blocked["reason"], "policy_blocked")

        ambiguous = SettingsController(provider=FakeSettingProvider(initial={"apps_theme": "light"})).execute(
            {
                "operation": "apply",
                "setting": "apps_theme",
                "scope": "auto",
                "value": "dark",
                "active_window": "Sample Studio",
            }
        )
        self.assertFalse(ambiguous["ok"])
        self.assertEqual(ambiguous["status"], "needs_user")
        self.assertEqual(ambiguous["reason"], "ambiguous_scope")

    def test_windows_personalize_provider_requires_supported_build_and_write_opt_in(self):
        prov_old = WindowsPersonalizeProvider(os_version=(10, 0, 14393), write_enabled=True)
        self.assertFalse(prov_old.is_supported())

        with patch.dict("os.environ", {}, clear=False):
            os_env = dict(**{"FLUX_SETTINGS_WRITE": "0"})
            with patch.dict("os.environ", os_env):
                prov = WindowsPersonalizeProvider(os_version=(10, 0, 22631))
                self.assertFalse(prov.write_enabled)


class Phase4DesktopAppAndSettingsUiaTests(unittest.TestCase):
    def _build_sample_app_fixture(self, *, initial_dark=False, moved_menu=False, delayed_polls=0, disabled=False):
        state = {
            "panel": "home",
            "dark_mode": bool(initial_dark),
            "pending_polls": 0,
            "pending_target": None,
            "auto_save": True,
            "clicks": [],
            "typed": [],
        }

        def current_elements(_timeout=0.5):
            if state["pending_polls"] > 0:
                state["pending_polls"] -= 1
                if state["pending_polls"] == 0 and state["pending_target"] is not None:
                    state["dark_mode"] = state["pending_target"]
                    state["pending_target"] = None

            if state["panel"] == "home":
                # When moved_menu=True, Appearance moved out of the main sidebar and must be reached
                # via moved 'Preferences' menu item or 'Find a setting' search box.
                if moved_menu:
                    return [
                        {"name": "Find a setting", "control_type": "Edit", "x": 180, "y": 90, "width": 220, "height": 34, "editable": True, "is_password": False},
                        {"name": "General", "control_type": "ListItem", "x": 120, "y": 220, "width": 160, "height": 36},
                        {"name": "Preferences", "control_type": "MenuItem", "x": 880, "y": 70, "width": 130, "height": 34},
                    ]
                return [
                    {"name": "Appearance", "control_type": "ListItem", "x": 120, "y": 260, "width": 160, "height": 36},
                    {"name": "Auto-save", "control_type": "CheckBox", "x": 520, "y": 300, "width": 90, "height": 32, "state": "on"},
                ]

            return [
                {"name": "Appearance", "control_type": "Text", "x": 420, "y": 110, "width": 180, "height": 30},
                {
                    "name": "Dark mode",
                    "control_type": "CheckBox",
                    "x": 540,
                    "y": 240,
                    "width": 110,
                    "height": 34,
                    "enabled": not disabled,
                    "state": "on" if state["dark_mode"] else "off",
                },
                {
                    "name": "Auto-save",
                    "control_type": "CheckBox",
                    "x": 540,
                    "y": 320,
                    "width": 110,
                    "height": 34,
                    "enabled": True,
                    "state": "on" if state["auto_save"] else "off",
                },
            ]

        def point_elements(nx, ny):
            for el in current_elements():
                if abs(el["x"] - nx) <= el["width"] / 2 and abs(el["y"] - ny) <= el["height"] / 2:
                    return [dict(el)]
            return []

        safety = SafetyGuard(mouse_takeover_enabled=False)
        ctrl = MagicMock(spec=WindowsController)
        ctrl.safety = safety
        ctrl.get_active_window.return_value = {"title": "Sample Studio", "hwnd": 404, "bounds": (0, 0, 1920, 1080), "display": (1920, 1080)}
        ctrl.list_windows.return_value = [{"title": "Sample Studio", "hwnd": 404, "minimized": False}]

        def fake_click(nx, ny, button="left", clicks=1, before_press=None):
            if before_press:
                before_press()
            state["clicks"].append((round(nx), round(ny)))
            hit = point_elements(nx, ny)
            if hit:
                name = hit[0]["name"]
                if name in {"Appearance", "Preferences"}:
                    state["panel"] = "appearance"
                elif name == "Dark mode" and hit[0].get("enabled", True):
                    target_val = not state["dark_mode"]
                    if delayed_polls > 0:
                        state["pending_polls"] = delayed_polls
                        state["pending_target"] = target_val
                    else:
                        state["dark_mode"] = target_val
                elif name == "Auto-save":
                    state["auto_save"] = not state["auto_save"]
            return (int(nx), int(ny))

        ctrl.click.side_effect = fake_click
        inspector = UIAutomationInspector(element_provider=current_elements, point_provider=point_elements)
        adapter = UiaSettingAdapter(controller=ctrl, inspector=inspector, poll_interval_s=0.0, max_polls=5)
        return state, ctrl, inspector, adapter

    def test_uia_preserves_state_in_grounding_and_sample_desktop_app_flow(self):
        # 1. Already correct in sample desktop app -> zero toggle clicks, unrelated Auto-save untouched
        state_ok, _ctrl_ok, inspector_ok, adapter_ok = self._build_sample_app_fixture(initial_dark=True)
        state_ok["panel"] = "appearance"
        snap = ScreenGrounder(inspector_ok).ground(hwnd=404, window_title="Sample Studio")
        dark_el = next(e for e in snap.elements if e.name == "Dark mode")
        self.assertEqual(dark_el.state, "on")
        self.assertIn('state="on"', dark_el.describe())

        already = adapter_ok.apply_toggle(
            window_title="Sample Studio",
            control_label="Dark mode",
            desired_state="on",
            navigation_labels=("Appearance", "Preferences"),
        )
        self.assertTrue(already["ok"])
        self.assertTrue(already["verified"])
        self.assertTrue(already["already_correct"])
        self.assertEqual(state_ok["clicks"], [])
        self.assertTrue(state_ok["auto_save"])

        # 2. Moved menu + delayed read-back + independent restore in sample desktop app
        state, _ctrl, _insp, adapter = self._build_sample_app_fixture(
            initial_dark=False, moved_menu=True, delayed_polls=2
        )
        changed = adapter.apply_toggle(
            window_title="Sample Studio",
            control_label="Dark mode",
            desired_state="on",
            navigation_labels=("Appearance", "Preferences"),
        )
        self.assertTrue(changed["ok"])
        self.assertTrue(changed["verified"])
        self.assertTrue(changed["changed"])
        self.assertTrue(state["dark_mode"])
        self.assertTrue(state["auto_save"])  # Unrelated setting untouched

        restored = adapter.restore_last("Sample Studio", "Dark mode")
        self.assertTrue(restored["ok"])
        self.assertTrue(restored["restored"])
        self.assertTrue(restored["verified"])
        self.assertFalse(state["dark_mode"])
        self.assertTrue(state["auto_save"])

        # 3. Disabled / policy-blocked control in desktop app -> clear handoff, zero clicks
        state_dis, _ctrl_dis, _insp_dis, adapter_dis = self._build_sample_app_fixture(
            initial_dark=False, disabled=True
        )
        state_dis["panel"] = "appearance"
        blocked = adapter_dis.apply_toggle(
            window_title="Sample Studio",
            control_label="Dark mode",
            desired_state="on",
        )
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["status"], "needs_user")
        self.assertEqual(blocked["reason"], "policy_blocked")
        self.assertEqual(state_dis["clicks"], [])

    def test_vision_and_outcome_verify_dark_mode_goal_only_on_matching_scope_readback(self):
        provider = FakeSettingProvider(initial={"apps_theme": "light"})
        safety = SafetyGuard(mouse_takeover_enabled=False)
        ctrl = MagicMock(spec=WindowsController)
        ctrl.safety = safety
        ctrl.get_active_window.return_value = {"title": "Settings", "hwnd": 77, "bounds": (0, 0, 1920, 1080), "display": (1920, 1080)}
        ctrl.list_windows.return_value = [{"title": "Settings", "hwnd": 77}]
        inspector = UIAutomationInspector(element_provider=lambda _t: [])
        executor = OSExecutor(controller=ctrl, safety=safety, ui_inspector=inspector)
        executor.settings = SettingsController(provider=provider)
        screen = ScreenCapture(max_edge=640, jpeg_quality=60, grabber=lambda: Image.new("RGB", (1920, 1080), (20, 20, 24)))

        responses = [
            ([("setting_control", {"operation": "apply", "setting": "apps_theme", "scope": "windows_apps", "value": "dark"})], ""),
            ([], "Dark mode chalu kar diya hai."),
        ]
        idx = {"i": 0}

        def fake_call(_jpeg, _prompt, _extra):
            r = responses[idx["i"]]
            idx["i"] += 1
            return r

        engine = VisionControlEngine(
            provider_name="TestVision",
            model_name="test-vlm",
            os_executor=executor,
            screen=screen,
            safety=safety,
            call_model=fake_call,
            extract_calls_and_text=lambda r: r,
            format_error=lambda e: (str(e), False),
            settle_delay=lambda _t: 0.0,
            grounder=ScreenGrounder(inspector),
        )
        outcome = engine.run("PC ka dark mode on karo")
        self.assertEqual(outcome.status, "verified")
        self.assertEqual(provider.read_independent("apps_theme"), "dark")

        # An unrelated dark web page without setting_control read-back never proves dark mode goal.
        fake_click_res = {"ok": True, "action": "click_id", "active_window": "Dark Page - Google Chrome"}
        click_outcome = ActionOutcome.record("click_id", fake_click_res, mode="vision", attempt_id="a1")
        self.assertFalse(click_outcome.proves_goal("PC ka dark mode on karo", fake_click_res, {"title": "Dark Page - Google Chrome"}))

        # Windows Settings playbook remains available as a hint
        hints = format_playbook_hints("PC ka dark mode on karo")
        self.assertIn("Windows Settings", hints)


if __name__ == "__main__":
    unittest.main()
