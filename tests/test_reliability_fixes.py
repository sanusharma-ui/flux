"""Regression tests for reliability fixes (slider, retry reset, hover guard, risky actions, window matching)."""

import unittest
from unittest.mock import MagicMock

from PIL import Image

from backend.ai.outcomes import ActionOutcome
from backend.ai.vision_engine import VisionControlEngine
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


def _mock_ctrl(safety: SafetyGuard) -> MagicMock:
    ctrl = MagicMock(spec=WindowsController)
    ctrl.safety = safety
    ctrl.get_active_window.return_value = {"hwnd": 7, "title": "Settings"}
    ctrl.list_windows.return_value = [{"hwnd": 7, "title": "Settings", "minimized": False}]
    ctrl.click.return_value = (500, 500)
    return ctrl


class SliderReliabilityTests(unittest.TestCase):
    def _make_slider_executor(self, slider_provider):
        safety = SafetyGuard(mouse_takeover_enabled=False)
        ctrl = _mock_ctrl(safety)
        slider = {
            "name": "Brightness",
            "control_type": "Slider",
            "x": 836,
            "y": 200,
            "width": 120,
            "height": 24,
            "value": 94.0,
            "min": 0.0,
            "max": 100.0,
        }
        inspector = UIAutomationInspector(
            element_provider=lambda _t: [dict(slider)],
            point_provider=lambda x, y: (
                [{"name": "Brightness", "control_type": "Slider"}]
                if 776 <= x <= 896 and 188 <= y <= 212
                else []
            ),
            slider_provider=slider_provider,
        )
        executor = OSExecutor(controller=ctrl, safety=safety, ui_inspector=inspector)
        snap = GroundingSnapshot(
            (GroundedElement(77, "Brightness", "Slider", 836, 200, 120, 24, value=94.0),),
            hwnd=7,
            window_title="Settings",
        )
        executor.set_grounding(snap)
        return executor, ctrl

    def test_set_slider_reads_back_and_verifies(self):
        executor, ctrl = self._make_slider_executor(
            lambda _target, val: {"supported": True, "minimum": 0.0, "maximum": 100.0, "previous": 94.0, "actual": val}
        )
        res = executor.execute("set_slider", {"element": 77, "value": 40})
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["verified"])
        self.assertEqual(res["requested"], 40.0)
        self.assertEqual(res["actual"], 40.0)
        ctrl.click.assert_not_called()

        outcome = ActionOutcome.record("set_slider", res, mode="live", attempt_id="a1")
        self.assertEqual(outcome.effect, "verified")
        self.assertTrue(res["effect_verified"])

    def test_set_slider_mismatch_returns_unverified_false(self):
        executor, _ = self._make_slider_executor(
            lambda _target, _val: {"supported": True, "minimum": 0.0, "maximum": 100.0, "previous": 94.0, "actual": 94.0}
        )
        res = executor.execute("set_slider", {"element": "Brightness", "value": 40})
        self.assertFalse(res["ok"])
        self.assertFalse(res["verified"])
        self.assertEqual(res["requested"], 40.0)
        self.assertEqual(res["actual"], 94.0)

        outcome = ActionOutcome.record("set_slider", res, mode="live", attempt_id="a2")
        self.assertEqual(outcome.effect, "unknown")
        self.assertFalse(res["effect_verified"])

    def test_clicks_on_slider_and_raw_coords_inside_slider_bounds_are_blocked(self):
        executor, ctrl = self._make_slider_executor(
            lambda _t, v: {"supported": True, "minimum": 0.0, "maximum": 100.0, "previous": 94.0, "actual": v}
        )
        for tool, args in (
            ("click_id", {"id": 77}),
            ("click", {"x": 883, "y": 200}),
            ("double_click", {"x": 836, "y": 200}),
            ("click_element", {"query": "Brightness"}),
        ):
            res = executor.execute(tool, args)
            self.assertFalse(res["ok"], f"{tool} should be blocked on slider")
            self.assertIn("set_slider", res["error"])
        ctrl.click.assert_not_called()

    def test_check_request_forces_fresh_read_before_reporting(self):
        safety = SafetyGuard(mouse_takeover_enabled=False)
        ctrl = _mock_ctrl(safety)
        slider = {
            "name": "Brightness",
            "control_type": "Slider",
            "x": 836,
            "y": 200,
            "width": 120,
            "height": 24,
            "value": 94.0,
            "min": 0.0,
            "max": 100.0,
        }
        inspector = UIAutomationInspector(
            element_provider=lambda _t: [dict(slider)],
            point_provider=lambda _x, _y: [dict(slider)],
        )
        executor = OSExecutor(controller=ctrl, safety=safety, ui_inspector=inspector)
        screen = ScreenCapture(
            max_edge=640,
            jpeg_quality=60,
            grabber=lambda: Image.new("RGB", (1000, 1000), (20, 20, 20)),
        )
        calls = iter([
            ([], "I checked, it is 40%."),  # Bare answer without fresh read must be rejected/nudged
            ([("find_ui_elements", {"query": "Brightness"})], ""),
            ([], "Brightness is currently at 94%."),
        ])
        engine = VisionControlEngine(
            provider_name="Test",
            model_name="test-vlm",
            os_executor=executor,
            screen=screen,
            safety=safety,
            call_model=lambda _j, _p, _e: next(calls),
            extract_calls_and_text=lambda r: r,
            format_error=lambda exc: (str(exc), False),
            settle_delay=lambda _t: 0.0,
            grounder=ScreenGrounder(inspector),
        )
        outcome = engine.run("check karo")
        self.assertEqual(outcome.reply, "Brightness is currently at 94%.")
        self.assertEqual(outcome.steps_taken, 2)


class RetryBlockResetTests(unittest.IsolatedAsyncioTestCase):
    async def test_live_retry_block_applies_to_all_click_tools_and_resets_on_table_change(self):
        from types import SimpleNamespace
        from backend.ai.live_session import GeminiLiveSession
        from tests.test_live_session import FakeLiveAsyncSession, _make_mock_executor

        elements = [
            {"name": "Continue", "control_type": "Button", "x": 921, "y": 874, "width": 100, "height": 36},
            {"name": "Accept all", "control_type": "Button", "x": 938, "y": 868, "width": 100, "height": 36},
        ]
        executor, ctrl, safety, *_ = _make_mock_executor(elements)
        # While banner covers Continue, hitting (921, 874) finds Accept all instead.
        banner_up = {"active": True}

        def point_provider(x, y):
            if banner_up["active"] and (x, y) == (921, 874):
                return [{"name": "Accept all", "control_type": "Button"}]
            return [el for el in elements if (x, y) == (el["x"], el["y"])]

        executor.ui_inspector._point_provider = point_provider
        img = Image.new("RGB", (640, 360), (20, 20, 20))
        live = GeminiLiveSession(
            os_executor=executor,
            safety=safety,
            screen=ScreenCapture(max_edge=512, jpeg_quality=65, diff_threshold=2.2, grabber=lambda: img),
        )
        live._post_action_settle_delay = lambda _: 0
        session = FakeLiveAsyncSession()

        async def publish():
            frame, snap = await live._capture_screen_frame()
            await live._publish_frame(session, frame, snap)
            return snap

        async def call(name, **args):
            c = SimpleNamespace(name=name, args=args, id="t1")
            await live._execute_tool_calls_locked(session, [c])
            return session.tool_responses[-1].response

        snap = await publish()
        cont_id = next(el.id for el in snap.elements if el.name == "Continue")
        accept_id = next(el.id for el in snap.elements if el.name == "Accept all")

        # 2 failures on Continue via click_id
        self.assertFalse((await call("click_id", id=cont_id))["ok"])
        self.assertFalse((await call("click_id", id=cont_id))["ok"])

        # Blocked across ALL click tools (click_id, click_element, click) on unchanged table
        for tool, args in (
            ("click_id", {"id": cont_id}),
            ("click_element", {"query": "Continue"}),
            ("click", {"x": 921, "y": 874}),
        ):
            blocked = await call(tool, **args)
            self.assertTrue(blocked.get("retry_blocked"), f"{tool} should be retry_blocked")

        # Accept the cookie banner -> element table changes (Accept all removed)
        def dismiss_banner(*_a, **_kw):
            banner_up["active"] = False
            elements[:] = [elements[0]]
            return (938, 868)

        ctrl.click.side_effect = dismiss_banner
        accepted = await call("click_id", id=accept_id)
        self.assertTrue(accepted["ok"], accepted)

        # Now failure counts reset because UI element table changed -> click_id on Continue succeeds!
        ctrl.click.side_effect = None
        ctrl.click.return_value = (921, 874)
        resumed = await call("click_id", id=cont_id)
        self.assertTrue(resumed["ok"], resumed)


class HoverGuardTests(unittest.TestCase):
    def test_container_before_hover_materializing_intended_button_succeeds(self):
        safety = SafetyGuard(mouse_takeover_enabled=False)
        ctrl = _mock_ctrl(safety)
        ctrl.get_active_window.return_value = {"hwnd": 7, "title": "Get in Touch | Sarvam AI - Google Chrome"}
        cont = {"name": "Continue", "control_type": "Button", "x": 921, "y": 874, "width": 100, "height": 36}
        container = [{"name": "", "control_type": "Group"}]
        button_hit = [{"name": "Continue", "control_type": "Button", "automation_id": "", "dialog": ""}]
        state = {"hovered": False}

        def on_move(*_a, **_kw):
            state["hovered"] = True
            return (921, 874)

        def on_click(*_a, before_press=None, **_kw):
            on_move()
            if before_press:
                before_press()
            return (921, 874)

        ctrl.move.side_effect = on_move
        ctrl.click.side_effect = on_click
        inspector = UIAutomationInspector(
            element_provider=lambda _t: [dict(cont)],
            point_provider=lambda _x, _y: button_hit if state["hovered"] else container,
        )
        executor = OSExecutor(controller=ctrl, safety=safety, ui_inspector=inspector)
        executor.set_grounding(GroundingSnapshot(
            (GroundedElement(96, "Continue", "Button", 921, 874, 100, 36),),
            hwnd=7,
            window_title="Get in Touch | Sarvam AI - Google Chrome",
        ))
        res = executor.execute("click_id", {"id": 96})
        self.assertTrue(res["ok"], res)
        ctrl.click.assert_called_once()

    def test_container_before_hover_materializing_overlay_button_still_blocks(self):
        safety = SafetyGuard(mouse_takeover_enabled=False)
        ctrl = _mock_ctrl(safety)
        ctrl.get_active_window.return_value = {"hwnd": 7, "title": "Get in Touch | Sarvam AI - Google Chrome"}
        cont = {"name": "Continue", "control_type": "Button", "x": 921, "y": 874, "width": 100, "height": 36}
        container = [{"name": "", "control_type": "Group"}]
        overlay_hit = [{"name": "Accept all", "control_type": "Button", "automation_id": "", "dialog": ""}]
        state = {"hovered": False}

        def on_move(*_a, **_kw):
            state["hovered"] = True
            return (921, 874)

        def on_click(*_a, before_press=None, **_kw):
            on_move()
            if before_press:
                before_press()
            return (921, 874)

        ctrl.move.side_effect = on_move
        ctrl.click.side_effect = on_click
        inspector = UIAutomationInspector(
            element_provider=lambda _t: [dict(cont)],
            point_provider=lambda _x, _y: overlay_hit if state["hovered"] else container,
        )
        executor = OSExecutor(controller=ctrl, safety=safety, ui_inspector=inspector)
        executor.set_grounding(GroundingSnapshot(
            (GroundedElement(96, "Continue", "Button", 921, 874, 100, 36),),
            hwnd=7,
            window_title="Get in Touch | Sarvam AI - Google Chrome",
        ))
        res = executor.execute("click_id", {"id": 96})
        self.assertFalse(res["ok"])
        self.assertIn("hover", res["error"].lower())


class RiskyAndAmbiguousActionTests(unittest.IsolatedAsyncioTestCase):
    async def test_ambiguous_start_triggers_question_and_blocks_close_click(self):
        from types import SimpleNamespace
        from backend.ai.live_session import GeminiLiveSession
        from tests.test_live_session import FakeLiveAsyncSession, _make_mock_executor

        elements = [{"name": "Close", "control_type": "Button", "x": 323, "y": 24, "width": 30, "height": 24}]
        executor, ctrl, safety, *_ = _make_mock_executor(elements)
        executor.ui_inspector._point_provider = lambda x, y: [elements[0]] if (x, y) == (323, 24) else []
        img = Image.new("RGB", (640, 360), (20, 20, 20))
        live = GeminiLiveSession(
            os_executor=executor,
            safety=safety,
            screen=ScreenCapture(max_edge=512, jpeg_quality=65, diff_threshold=2.2, grabber=lambda: img),
        )
        live._post_action_settle_delay = lambda _: 0
        session = FakeLiveAsyncSession()
        frame, snap = await live._capture_screen_frame()
        await live._publish_frame(session, frame, snap)

        live._begin_request("start")
        c = SimpleNamespace(name="click_id", args={"id": snap.elements[0].id}, id="c1")
        await live._execute_tool_calls_locked(session, [c])
        resp = session.tool_responses[-1].response
        self.assertFalse(resp["ok"])
        self.assertEqual(resp["status"], "needs_user")
        self.assertTrue(resp.get("question"))
        ctrl.click.assert_not_called()

    async def test_risky_actions_require_confirmation_in_code_then_proceed_after_yes(self):
        from types import SimpleNamespace
        from backend.ai.live_session import GeminiLiveSession
        from tests.test_live_session import FakeLiveAsyncSession, _make_mock_executor

        risky_labels = [
            ("Close", "Button", "close"),
            ("Submit", "Button", "submit"),
            ("Delete account", "Button", "delete"),
            ("Reset settings", "Button", "reset"),
            ("I agree to the terms of service and privacy policy.", "CheckBox", "accept_terms"),
        ]
        for label, ctype, expected_cat in risky_labels:
            with self.subTest(category=expected_cat):
                elements = [{"name": label, "control_type": ctype, "x": 500, "y": 500, "width": 120, "height": 32}]
                if ctype == "CheckBox":
                    elements[0]["state"] = "off"
                executor, ctrl, safety, *_ = _make_mock_executor(elements)
                executor.ui_inspector._point_provider = lambda x, y, el=elements[0]: [el] if (x, y) == (500, 500) else []
                img = Image.new("RGB", (640, 360), (20, 20, 20))
                live = GeminiLiveSession(
                    os_executor=executor,
                    safety=safety,
                    screen=ScreenCapture(max_edge=512, jpeg_quality=65, diff_threshold=2.2, grabber=lambda: img),
                )
                live._post_action_settle_delay = lambda _: 0
                session = FakeLiveAsyncSession()
                frame, snap = await live._capture_screen_frame()
                await live._publish_frame(session, frame, snap)

                live._begin_request("help with this page")
                c1 = SimpleNamespace(name="click_id", args={"id": snap.elements[0].id}, id="r1")
                await live._execute_tool_calls_locked(session, [c1])
                blocked = session.tool_responses[-1].response
                self.assertFalse(blocked["ok"])
                self.assertEqual(blocked["status"], "needs_user")
                self.assertTrue(blocked["requires_confirmation"])
                self.assertEqual(blocked["risk_category"], expected_cat)
                ctrl.click.assert_not_called()

                # User explicitly confirms -> allowed
                live._begin_request("yes")
                c2 = SimpleNamespace(name="click_id", args={"id": snap.elements[0].id}, id="r2")
                await live._execute_tool_calls_locked(session, [c2])
                confirmed = session.tool_responses[-1].response
                self.assertTrue(confirmed["ok"], confirmed)
                ctrl.click.assert_called_once()

    def test_confirmation_reply_variants_and_negations(self):
        from backend.os_control.intent import is_check_request, is_confirmation_reply

        for text in (
            "Yes, confirm close the settings app.",
            "Yes, close it",
            "Ok, go ahead",
            "Haan band kar do",
            "हाँ, बंद कर दो",
            "हाँ",
        ):
            self.assertTrue(is_confirmation_reply(text), text)
        for text in (
            "No, cancel",
            "Yes, don't close it",
            "Nahi band mat karo",
            "नहीं",
            "",
        ):
            self.assertFalse(is_confirmation_reply(text), text)
        self.assertFalse(is_check_request("Yes, confirm close the settings app."))

    async def test_live_close_settings_multiword_confirmation_and_alt_f4_succeeds(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from backend.ai.live_session import GeminiLiveSession
        from tests.test_live_session import FakeLiveAsyncSession, _make_mock_executor

        elements = [{"name": "Close Settings", "control_type": "Button", "x": 980, "y": 20, "width": 40, "height": 30}]
        executor, ctrl, safety, *_ = _make_mock_executor(elements)
        executor.ui_inspector._point_provider = lambda x, y: [elements[0]] if (x, y) == (980, 20) else []
        traces = []
        img = Image.new("RGB", (640, 360), (20, 20, 20))
        live = GeminiLiveSession(
            os_executor=executor,
            safety=safety,
            screen=ScreenCapture(max_edge=512, jpeg_quality=65, diff_threshold=2.2, grabber=lambda: img),
        )
        live._post_action_settle_delay = lambda _: 0
        session = FakeLiveAsyncSession()
        frame, snap = await live._capture_screen_frame()
        await live._publish_frame(session, frame, snap)

        with patch("backend.ai.live_session.trace", side_effect=lambda cat, kind, msg, **kw: traces.append((cat, kind, msg))):
            live._begin_request("ठीक है। अब सेटिंग्स क्लोज कर दो।")
            c1 = SimpleNamespace(name="click_id", args={"id": snap.elements[0].id}, id="cs1")
            await live._execute_tool_calls_locked(session, [c1])
            blocked = session.tool_responses[-1].response
            self.assertFalse(blocked["ok"])
            self.assertTrue(blocked["requires_confirmation"])
            self.assertEqual(blocked["risk_category"], "close")
            ctrl.click.assert_not_called()

            live._begin_request("Yes, confirm close the settings app.")
            c2 = SimpleNamespace(name="click_id", args={"id": snap.elements[0].id}, id="cs2")
            await live._execute_tool_calls_locked(session, [c2])
            resp2 = session.tool_responses[-1].response
            self.assertTrue(resp2["ok"], resp2)
            ctrl.click.assert_called_once()

            c3 = SimpleNamespace(name="hotkey", args={"keys": ["alt", "f4"]}, id="cs3")
            await live._execute_tool_calls_locked(session, [c3])
            resp3 = session.tool_responses[-1].response
            self.assertTrue(resp3["ok"], resp3)
            ctrl.hotkey.assert_called_once_with(["alt", "f4"])

            live._output_transcript_buf.append("Settings has been closed.")
            live._flush_output_transcript()
            self.assertFalse(any(kind == "unverified_check_reply" for _, kind, _ in traces))

    async def test_vision_engine_requires_confirmation_on_risky_click(self):
        from backend.control.task_state import TaskState

        safety = SafetyGuard(mouse_takeover_enabled=False)
        ctrl = _mock_ctrl(safety)
        el = {"name": "Reset all settings", "control_type": "Button", "x": 500, "y": 500, "width": 140, "height": 36}
        inspector = UIAutomationInspector(
            element_provider=lambda _t: [dict(el)],
            point_provider=lambda _x, _y: [dict(el)],
        )
        executor = OSExecutor(controller=ctrl, safety=safety, ui_inspector=inspector)
        screen = ScreenCapture(max_edge=640, jpeg_quality=60, grabber=lambda: Image.new("RGB", (1000, 1000), (20, 20, 20)))
        responses = iter([
            ([("click_id", {"id": 1})], ""),
            ([("click_id", {"id": 1})], ""),
            ([], "Reset clicked."),
        ])
        engine = VisionControlEngine(
            provider_name="Test",
            model_name="test-vlm",
            os_executor=executor,
            screen=screen,
            safety=safety,
            call_model=lambda _j, _p, _e: next(responses),
            extract_calls_and_text=lambda r: r,
            format_error=lambda exc: (str(exc), False),
            settle_delay=lambda _t: 0.0,
            grounder=ScreenGrounder(inspector),
        )
        ts = TaskState.start("handle network issue", owner="desktop", generation=1)
        out1 = engine.run("handle network issue", task_state=ts)
        self.assertTrue(out1.needs_followup)
        self.assertEqual(out1.status, "needs_user")
        ctrl.click.assert_not_called()

        out2 = engine.run("handle network issue", task_state=ts, ephemeral_correction="haan")
        self.assertFalse(out2.needs_followup)
        ctrl.click.assert_called_once()


class WindowMatchingTests(unittest.TestCase):
    def test_focus_window_chromium_matches_google_chrome_and_edge_aliases(self):
        safety = SafetyGuard(mouse_takeover_enabled=False)
        ctrl = WindowsController(safety=safety)
        ctrl.user32 = None
        ctrl.list_windows = MagicMock(return_value=[
            {"title": "Settings", "hwnd": 1, "minimized": False},
            {"title": "Sarvam AI - Google Chrome", "hwnd": 2, "minimized": False},
        ])
        self.assertEqual(ctrl.focus_window("Chromium"), "Sarvam AI - Google Chrome")

        ctrl.list_windows = MagicMock(return_value=[
            {"title": "Knowledge Base", "hwnd": 1, "minimized": False},
            {"title": "Docs - Microsoft Edge", "hwnd": 2, "minimized": False},
        ])
        self.assertEqual(ctrl.focus_window("edge"), "Docs - Microsoft Edge")

    def test_focus_window_error_includes_open_windows_list(self):
        safety = SafetyGuard(mouse_takeover_enabled=False)
        ctrl = WindowsController(safety=safety)
        ctrl.user32 = None
        ctrl.list_windows = MagicMock(return_value=[
            {"title": "Settings", "hwnd": 1, "minimized": False},
            {"title": "Untitled - Notepad", "hwnd": 2, "minimized": False},
        ])
        with self.assertRaises(RuntimeError) as ctx:
            ctrl.focus_window("Spotify")
        msg = str(ctx.exception)
        self.assertIn("Settings", msg)
        self.assertIn("Untitled - Notepad", msg)


if __name__ == "__main__":
    unittest.main()
