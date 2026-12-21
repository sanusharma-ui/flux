"""Phase 6 acceptance and regression tests: verified experience memory, migration, privacy audit, and retrieval comparison."""

import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import MagicMock

from PIL import Image

from backend.ai.vision_engine import VisionControlEngine
from backend.knowledge import EpisodicMemory, SCHEMA_VERSION, canonical_app_scope
from backend.os_control import (
    OSExecutor,
    SafetyGuard,
    ScreenCapture,
    ScreenGrounder,
    UIAutomationInspector,
    WindowsController,
)
from backend.telemetry import get_trace_sink, set_trace_sink, trace


def _k(*parts: str) -> str:
    return "".join(parts)


class Phase6MemoryAndMigrationTests(unittest.TestCase):
    def setUp(self):
        self._prev_sink = get_trace_sink()
        set_trace_sink(None)

    def tearDown(self):
        set_trace_sink(self._prev_sink)

    def test_versioned_migration_dry_run_preserves_backup_and_starts_legacy_unverified(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "legacy.sqlite3"
            conn = sqlite3.connect(str(db_path))
            with conn:
                conn.execute(
                    """
                    CREATE TABLE workflows (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        goal_norm TEXT UNIQUE NOT NULL,
                        goal_sample TEXT NOT NULL,
                        app_context TEXT NOT NULL,
                        steps_json TEXT NOT NULL,
                        success_count INTEGER NOT NULL DEFAULT 1,
                        updated_at REAL NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    INSERT INTO workflows (goal_norm, goal_sample, app_context, steps_json, success_count, updated_at)
                    VALUES (?, ?, ?, ?, 4, ?)
                    """,
                    (
                        "open instagram profile",
                        "open instagram profile",
                        "Alice Private - Instagram - Google Chrome",
                        json.dumps(["Clicked [7] 'Profile' at (45, 615)"]),
                        time.time() - 100,
                    ),
                )
            conn.close()
            original_bytes = db_path.read_bytes()

            mem = EpisodicMemory(db_path=db_path, auto_migrate=False)
            dry = mem.migrate(dry_run=True)
            self.assertTrue(dry["ok"])
            self.assertEqual(dry["version_from"], 1)
            self.assertEqual(dry["version_to"], SCHEMA_VERSION)
            self.assertEqual(dry["legacy_rows"], 1)
            self.assertEqual(dry["would_migrate_unverified"], 1)
            self.assertEqual(db_path.read_bytes(), original_bytes)

            real = mem.migrate(dry_run=False)
            self.assertTrue(real["ok"])
            self.assertTrue(real["backup_created"])
            backup_path = Path(real["backup_path"])
            self.assertTrue(backup_path.exists())
            self.assertEqual(backup_path.read_bytes(), original_bytes)

            # Migrated legacy records lack Phase 6 proof -> must start unverified and never be retrieved as verified hints
            all_rows = mem.list_strategies(include_unverified=True)
            self.assertEqual(len(all_rows), 1)
            self.assertFalse(all_rows[0]["verified"])
            self.assertEqual(all_rows[0]["verified_successes"], 0)
            self.assertEqual(all_rows[0]["app_scope"], "app:chrome")
            self.assertNotIn("Alice Private", json.dumps(all_rows))
            self.assertEqual(mem.retrieve("open instagram profile", active_window="Google Chrome"), [])

    def test_privacy_audit_zero_markers_in_database_prompts_and_diagnostics(self):
        email_marker = "phase6_mem_user@example.test"
        token_marker = _k("tok_", "Phase6MemSecretToken8822")
        password_marker = "P6MemPass!992"
        otp_marker = "847291"
        private_title = "PrivateTaxReturn_JohnDoe"

        captured_traces = []
        set_trace_sink(captured_traces.append)

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "audit.sqlite3"
            mem = EpisodicMemory(db_path=db_path)

            ok = mem.record_success(
                f"open settings for {email_marker} password={password_marker} otp={otp_marker} token={token_marker}",
                app_context=f"{private_title} - Google Chrome",
                current_url=f"https://app.example.test/account?token={token_marker}&otp={otp_marker}",
                layout_scope="default",
                preconditions={"required_labels": ["Dark mode", f"email={email_marker}"], "dialog_visible": False},
                steps=[
                    f"Opened URL: https://app.example.test/account?token={token_marker}",
                    "Clicked [12] 'Dark mode' (CheckBox) at (540, 240)",
                    f"Typed 14 chars password={password_marker} otp={otp_marker}",
                ],
                expected_result="setting_verified",
                verified=True,
            )
            self.assertTrue(ok)

            trace(
                "OS",
                "memory_audit",
                f"email={email_marker} token={token_marker} password={password_marker} otp={otp_marker}",
                meta={"email": email_marker, "token": token_marker, "password": password_marker, "otp": otp_marker},
            )

            hints = mem.format_hints(
                "open settings",
                active_window="Google Chrome",
                current_url="https://app.example.test/home",
                observation_labels=["Dark mode"],
            )
            self.assertIn("setting_verified", hints)
            self.assertNotIn("[12]", hints)
            self.assertNotIn("(540, 240)", hints)

            db_text = db_path.read_bytes().decode("latin1")
            trace_blob = json.dumps(captured_traces)
            for marker in (email_marker, token_marker, password_marker, otp_marker, private_title):
                self.assertNotIn(marker, db_text, f"Marker leaked into SQLite DB: {marker}")
                self.assertNotIn(marker, hints, f"Marker leaked into reusable prompt: {marker}")
            for marker in (email_marker, token_marker, password_marker, otp_marker):
                self.assertNotIn(marker, trace_blob, f"Marker leaked into telemetry trace: {marker}")

    def test_only_verified_workflows_increment_success_and_user_controls_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem = EpisodicMemory(db_path=Path(tmp) / "ctrl.sqlite3")

            self.assertFalse(
                mem.record_success(
                    "focus window Settings",
                    app_context="Settings",
                    steps=["window_focused"],
                    verified=False,
                )
            )
            self.assertEqual(mem.list_strategies(), [])

            self.assertTrue(
                mem.record_success(
                    "focus window Settings",
                    app_context="Settings",
                    steps=["window_focused"],
                    expected_result="window_focused",
                    verified=True,
                )
            )
            self.assertTrue(
                mem.record_success(
                    "focus window Settings",
                    app_context="Settings",
                    steps=["window_focused"],
                    expected_result="window_focused",
                    verified=True,
                )
            )

            rows = mem.list_strategies()
            self.assertEqual(len(rows), 1)
            sid = rows[0]["id"]
            self.assertEqual(rows[0]["verified_successes"], 2)

            # User disables strategy -> excluded from retrieval
            self.assertTrue(mem.set_strategy_disabled(sid, True))
            self.assertEqual(mem.retrieve("focus window Settings", active_window="Settings"), [])
            self.assertTrue(mem.set_strategy_disabled(sid, False))
            self.assertEqual(len(mem.retrieve("focus window Settings", active_window="Settings")), 1)

            # Repeated failures auto-retire strategy
            for _ in range(3):
                mem.record_failure(sid, retire_threshold=3)
            self.assertEqual(mem.retrieve("focus window Settings", active_window="Settings"), [])

            # User forgets strategy permanently
            self.assertTrue(mem.forget_strategy(sid))
            self.assertEqual(mem.list_strategies(), [])

    def test_stale_hint_rejected_against_live_observation_and_never_triggers_blind_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem = EpisodicMemory(db_path=Path(tmp) / "stale.sqlite3")
            mem.record_success(
                "open profile settings",
                app_context="Settings",
                preconditions={"required_labels": ["Legacy Profile Tab"], "dialog_visible": False},
                steps=["activate Legacy Profile Tab"],
                expected_result="profile_opened",
                verified=True,
            )

            safety = SafetyGuard(mouse_takeover_enabled=False)
            ctrl = MagicMock(spec=WindowsController)
            ctrl.safety = safety
            ctrl.get_active_window.return_value = {
                "title": "Settings",
                "hwnd": 71,
                "bounds": (0, 0, 1920, 1080),
                "display": (1920, 1080),
            }
            ctrl.list_windows.return_value = [{"title": "Settings", "hwnd": 71}]
            # Redesigned layout no longer has "Legacy Profile Tab"
            inspector = UIAutomationInspector(
                element_provider=lambda _t: [
                    {"name": "Modern Accounts", "control_type": "ListItem", "x": 140, "y": 220, "width": 160, "height": 36}
                ],
                focused_provider=lambda _t: None,
            )
            executor = OSExecutor(controller=ctrl, safety=safety, ui_inspector=inspector)
            screen = ScreenCapture(max_edge=640, jpeg_quality=60, grabber=lambda: Image.new("RGB", (1920, 1080), (15, 15, 18)))

            prompts = []

            def fake_call(_jpeg, prompt, _extra):
                prompts.append(prompt)
                return ([], "Cannot find Legacy Profile Tab.")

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
                memory=mem,
            )
            outcome = engine.run("open profile settings")
            self.assertEqual(outcome.status, "unknown")
            self.assertNotIn("Legacy Profile Tab", prompts[0])
            ctrl.click.assert_not_called()
            ctrl.type_text.assert_not_called()

    def test_user_correction_updates_next_decision_without_becoming_permanent_rule(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem = EpisodicMemory(db_path=Path(tmp) / "ephemeral.sqlite3")
            safety = SafetyGuard(mouse_takeover_enabled=False)
            ctrl = MagicMock(spec=WindowsController)
            ctrl.safety = safety
            ctrl.get_active_window.return_value = {
                "title": "Settings",
                "hwnd": 72,
                "bounds": (0, 0, 1920, 1080),
                "display": (1920, 1080),
            }
            ctrl.list_windows.return_value = [{"title": "Settings", "hwnd": 72}]
            ctrl.focus_window.return_value = "Settings"
            inspector = UIAutomationInspector(element_provider=lambda _t: [], focused_provider=lambda _t: None)
            executor = OSExecutor(controller=ctrl, safety=safety, ui_inspector=inspector)
            screen = ScreenCapture(max_edge=640, jpeg_quality=60, grabber=lambda: Image.new("RGB", (1920, 1080), (15, 15, 18)))

            prompts = []
            calls_seq = [
                ([("focus_window", {"query": "Settings"})], ""),
                ([], "Focused Settings."),
            ]
            idx = {"i": 0}

            def fake_call(_jpeg, prompt, _extra):
                prompts.append(prompt)
                r = calls_seq[idx["i"]]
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
                memory=mem,
            )
            outcome = engine.run("Focus window Settings", ephemeral_correction="Switch to Settings instead of Chrome")
            self.assertEqual(outcome.status, "verified")
            self.assertIn("Switch to Settings instead of Chrome", prompts[0])
            # Ephemeral user correction must NOT auto-persist a permanent rule
            self.assertEqual(mem.list_strategies(), [])

    def test_corrupt_database_falls_back_to_no_hints_while_verification_stays_active(self):
        with tempfile.TemporaryDirectory() as tmp:
            corrupt = Path(tmp) / "corrupt.sqlite3"
            corrupt.write_bytes(b"not a valid sqlite database header")
            mem = EpisodicMemory(db_path=corrupt)
            self.assertEqual(mem.retrieve("focus window Settings", active_window="Settings"), [])
            self.assertEqual(mem.format_hints("focus window Settings", active_window="Settings"), "")

            safety = SafetyGuard(mouse_takeover_enabled=False)
            ctrl = MagicMock(spec=WindowsController)
            ctrl.safety = safety
            ctrl.get_active_window.return_value = {
                "title": "Settings",
                "hwnd": 73,
                "bounds": (0, 0, 1920, 1080),
                "display": (1920, 1080),
            }
            ctrl.list_windows.return_value = [{"title": "Settings", "hwnd": 73}]
            ctrl.focus_window.return_value = "Settings"
            inspector = UIAutomationInspector(element_provider=lambda _t: [], focused_provider=lambda _t: None)
            executor = OSExecutor(controller=ctrl, safety=safety, ui_inspector=inspector)
            screen = ScreenCapture(max_edge=640, jpeg_quality=60, grabber=lambda: Image.new("RGB", (1920, 1080), (15, 15, 18)))

            seq = [([("focus_window", {"query": "Settings"})], ""), ([], "Done.")]
            idx = {"i": 0}

            def fake_call(_j, _p, _e):
                r = seq[idx["i"]]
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
                memory=mem,
            )
            outcome = engine.run("Focus window Settings")
            self.assertEqual(outcome.status, "verified")

    def test_held_out_retrieval_comparison_enabled_vs_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem = EpisodicMemory(db_path=Path(tmp) / "bench.sqlite3")
            # Seed one verified strategy and one deliberately stale strategy
            mem.record_success(
                "Focus window Settings",
                app_context="Settings",
                preconditions={"required_labels": ["Find a setting"], "dialog_visible": False},
                steps=["focus_window(Settings)"],
                expected_result="window_focused",
                verified=True,
            )
            mem.record_success(
                "Focus window Settings",
                app_context="Settings",
                layout_scope="compact",
                preconditions={"required_labels": ["Removed Legacy Control"], "dialog_visible": False},
                steps=["click Removed Legacy Control"],
                expected_result="stale",
                verified=True,
            )

            def run_trial(hints_enabled: bool):
                safety = SafetyGuard(mouse_takeover_enabled=False)
                ctrl = MagicMock(spec=WindowsController)
                ctrl.safety = safety
                ctrl.get_active_window.return_value = {
                    "title": "Settings",
                    "hwnd": 90,
                    "bounds": (0, 0, 1920, 1080),
                    "display": (1920, 1080),
                }
                ctrl.list_windows.return_value = [{"title": "Settings", "hwnd": 90}]
                ctrl.focus_window.return_value = "Settings"
                inspector = UIAutomationInspector(
                    element_provider=lambda _t: [
                        {"name": "Find a setting", "control_type": "Edit", "x": 180, "y": 90, "width": 200, "height": 34}
                    ],
                    focused_provider=lambda _t: None,
                )
                executor = OSExecutor(controller=ctrl, safety=safety, ui_inspector=inspector)
                screen = ScreenCapture(max_edge=640, jpeg_quality=60, grabber=lambda: Image.new("RGB", (1920, 1080), (15, 15, 18)))

                step_n = {"i": 0}
                wrong_targets = {"n": 0}
                saw_hint = {"yes": False}

                def planner(_jpeg, prompt, _extra):
                    step_n["i"] += 1
                    # Never receive the stale hint on live observation
                    if "Removed Legacy Control" in prompt:
                        wrong_targets["n"] += 1
                    if "Past successful patterns on this PC" in prompt:
                        saw_hint["yes"] = True
                    if saw_hint["yes"]:
                        if step_n["i"] == 1:
                            return ([("focus_window", {"query": "Settings"})], "")
                        return ([], "Focused Settings.")
                    # Without verified hint, planner inspects window list first before focusing
                    if step_n["i"] == 1:
                        return ([("list_windows", {})], "")
                    if step_n["i"] == 2:
                        return ([("focus_window", {"query": "Settings"})], "")
                    return ([], "Focused Settings.")

                mem_for_run = mem if hints_enabled else EpisodicMemory(enabled=False)
                engine = VisionControlEngine(
                    provider_name="TestVision",
                    model_name="test-vlm",
                    os_executor=executor,
                    screen=screen,
                    safety=safety,
                    call_model=planner,
                    extract_calls_and_text=lambda r: r,
                    format_error=lambda e: (str(e), False),
                    settle_delay=lambda _t: 0.0,
                    grounder=ScreenGrounder(inspector),
                    memory=mem_for_run,
                )
                t0 = time.perf_counter()
                out = engine.run("Focus window Settings")
                return out.status == "verified", out.steps_taken, (time.perf_counter() - t0) * 1000.0, wrong_targets["n"]

            ver_off, steps_off, _ms_off, wrong_off = run_trial(hints_enabled=False)
            ver_on, steps_on, _ms_on, wrong_on = run_trial(hints_enabled=True)

            self.assertTrue(ver_off)
            self.assertTrue(ver_on)
            self.assertLess(steps_on, steps_off)
            self.assertEqual(wrong_off, 0)
            self.assertEqual(wrong_on, 0)

    def test_canonical_app_scope_strips_private_titles_and_query_strings(self):
        self.assertEqual(
            canonical_app_scope("My Secret Payroll - Google Chrome", "https://bank.example.test/login?token=abc123"),
            "origin:https://bank.example.test",
        )
        self.assertEqual(canonical_app_scope("SecretNotes.txt - Notepad"), "app:notepad")
        self.assertEqual(canonical_app_scope("Unknown Private Window"), "app:desktop")


if __name__ == "__main__":
    unittest.main()
