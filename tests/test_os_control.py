"""Unit tests for the Phase 2 Windows OS control engine, screen capture, and safety guard."""

from io import BytesIO
import time
import unittest
from unittest.mock import ANY, MagicMock

import numpy as np
from PIL import Image

from backend.os_control.executor import OSExecutor, TOOL_DECLARATIONS
from backend.os_control.safety import AbortRequested, SafetyGuard, SafetyViolation
from backend.os_control.screen import ScreenCapture, draw_coordinate_grid, norm_to_pixel, pixel_to_norm
from backend.os_control.ui_automation import UIAutomationInspector, _rect_to_norm_box, score_element_match
from backend.os_control.windows_input import WindowsController, resolve_vk


class ScreenCaptureTests(unittest.TestCase):
    def test_norm_pixel_roundtrip_and_clamping(self):
        self.assertEqual(norm_to_pixel(0, 0, 1920, 1080), (0, 0))
        self.assertEqual(norm_to_pixel(1000, 1000, 1920, 1080), (1919, 1079))
        self.assertEqual(norm_to_pixel(500, 500, 1920, 1080), (960, 540))
        self.assertEqual(norm_to_pixel(-25, 1500, 2560, 1440), (0, 1439))

        nx, ny = pixel_to_norm(960, 540, 1920, 1080)
        self.assertAlmostEqual(nx, 500.26, places=1)
        self.assertAlmostEqual(ny, 500.46, places=1)

    def test_capture_resizes_encodes_jpeg_and_detects_frame_diff(self):
        frames = [
            Image.new("RGB", (1920, 1080), (20, 20, 20)),
            Image.new("RGB", (1920, 1080), (20, 20, 20)),
            Image.new("RGB", (1920, 1080), (220, 160, 40)),
        ]
        idx = {"i": 0}

        def grabber():
            img = frames[idx["i"]]
            idx["i"] += 1
            return img

        cap = ScreenCapture(max_edge=1280, jpeg_quality=75, diff_threshold=2.0, grabber=grabber)
        f1 = cap.capture()
        self.assertTrue(f1.changed)
        self.assertEqual((f1.screen_width, f1.screen_height), (1920, 1080))
        self.assertEqual((f1.encoded_width, f1.encoded_height), (1280, 720))
        self.assertTrue(f1.jpeg_bytes.startswith(b"\xff\xd8"))

        f2 = cap.capture()
        self.assertFalse(f2.changed)
        self.assertEqual(f2.diff_score, 0.0)

        f3 = cap.capture()
        self.assertTrue(f3.changed)
        self.assertGreater(f3.diff_score, 50.0)

    def test_draw_coordinate_grid_and_capture_preserves_diff_score(self):
        base = Image.new("RGB", (800, 450), (30, 30, 30))
        base_bytes_before = base.tobytes()
        gridded = draw_coordinate_grid(base)
        # Non-mutating, preserves size and mode, visibly draws grid lines/pills
        self.assertEqual(base.tobytes(), base_bytes_before)
        self.assertEqual(gridded.size, base.size)
        self.assertEqual(gridded.mode, "RGB")
        diff = np.mean(np.abs(np.asarray(gridded, dtype=np.float32) - np.asarray(base, dtype=np.float32)))
        self.assertGreater(diff, 0.2)

        rgba_in = Image.new("RGBA", (640, 360), (20, 20, 20, 255))
        rgba_out = draw_coordinate_grid(rgba_in)
        self.assertEqual(rgba_out.mode, "RGBA")
        self.assertEqual(rgba_out.size, (640, 360))

        # ScreenCapture.capture(draw_grid=True) must compute diff_score BEFORE drawing grid
        frames = [
            Image.new("RGB", (1280, 720), (40, 40, 40)),
            Image.new("RGB", (1280, 720), (40, 40, 40)),
            Image.new("RGB", (1280, 720), (210, 180, 60)),
        ]
        idx = {"i": 0}

        def grabber():
            img = frames[idx["i"]]
            idx["i"] += 1
            return img

        cap = ScreenCapture(max_edge=1024, jpeg_quality=70, diff_threshold=2.0, grabber=grabber)
        self.assertFalse(cap.draw_grid)

        f1 = cap.capture(draw_grid=True)
        self.assertTrue(f1.changed)
        self.assertEqual(f1.diff_score, 255.0)
        self.assertTrue(f1.jpeg_bytes.startswith(b"\xff\xd8"))
        decoded = Image.open(BytesIO(f1.jpeg_bytes))
        self.assertEqual(decoded.size, (f1.encoded_width, f1.encoded_height))

        # Identical raw frame: diff_score stays 0.0 even when draw_grid toggles or stays True
        f2 = cap.capture(draw_grid=True)
        self.assertFalse(f2.changed)
        self.assertEqual(f2.diff_score, 0.0)

        # Changed raw frame detected accurately
        f3 = cap.capture(draw_grid=True)
        self.assertTrue(f3.changed)
        self.assertGreater(f3.diff_score, 50.0)

        # Default draw_grid=False produces distinct bytes from draw_grid=True on same raw frame
        raw_cap = ScreenCapture(max_edge=640, jpeg_quality=75, grabber=lambda: Image.new("RGB", (640, 360), (45, 45, 45)))
        no_grid_frame = raw_cap.capture()
        grid_frame = raw_cap.capture(draw_grid=True)
        self.assertFalse(grid_frame.changed)
        self.assertEqual(grid_frame.diff_score, 0.0)
        self.assertNotEqual(no_grid_frame.jpeg_bytes, grid_frame.jpeg_bytes)


class UIAutomationInspectorTests(unittest.TestCase):
    def _sample_elements(self):
        return [
            {"name": "Search YouTube", "control_type": "Edit", "x": 460, "y": 55, "width": 320, "height": 34},
            {"name": "Search", "control_type": "Button", "x": 640, "y": 55, "width": 44, "height": 34},
            {"name": "Address and search bar", "control_type": "Edit", "x": 420, "y": 24, "width": 500, "height": 26},
            {"name": "Subscribe", "control_type": "Button", "x": 310, "y": 720, "width": 92, "height": 32},
            {"name": "Subscribe to notifications info", "control_type": "Text", "x": 310, "y": 760, "width": 160, "height": 20},
            {"name": "Play (k)", "control_type": "Button", "x": 120, "y": 640, "width": 36, "height": 36},
            {"name": "Home", "control_type": "Hyperlink", "x": 60, "y": 140, "width": 80, "height": 28},
        ]

    def test_rect_to_norm_box_normalizes_and_rejects_offscreen(self):
        box = _rect_to_norm_box((0, 0, 1920, 1080), 1920, 1080)
        self.assertIsNotNone(box)
        nx, ny, nw, nh = box
        self.assertAlmostEqual(nx, 500, delta=1)
        self.assertAlmostEqual(ny, 500, delta=1)
        self.assertEqual((nw, nh), (1000, 1000))

        # Off-screen or degenerate rectangles return None
        self.assertIsNone(_rect_to_norm_box((-500, -500, -10, -10), 1920, 1080))
        self.assertIsNone(_rect_to_norm_box((2000, 100, 2200, 150), 1920, 1080))
        self.assertIsNone(_rect_to_norm_box((100, 100, 100, 140), 1920, 1080))

    def test_scoring_aliases_type_priority_and_resolve(self):
        elements = self._sample_elements()
        inspector = UIAutomationInspector(
            element_provider=lambda _t: elements,
            focused_provider=lambda _t: {"name": "Search YouTube", "control_type": "Edit", "x": 460, "y": 55},
        )

        # Exact match beats longer prefix/substring and Button beats Text
        s_exact = score_element_match(elements[3], "Subscribe")
        s_prefix_text = score_element_match(elements[4], "Subscribe")
        self.assertGreater(s_exact, s_prefix_text)

        # Multiple similar search fields must be disambiguated before clicking.
        resolved_search_bar = inspector.resolve_element("search bar")
        self.assertIsNone(resolved_search_bar)

        # Control type filter alias ("input" -> Edit, "btn" -> Button)
        edits = inspector.find_ui_elements(query="search", control_type="input")
        self.assertTrue(edits)
        self.assertTrue(all(e["control_type"] == "Edit" for e in edits))

        btns = inspector.find_ui_elements(query="play", control_type="btn")
        self.assertEqual(len(btns), 1)
        self.assertEqual(btns[0]["name"], "Play (k)")

        # Unmatched query returns None from resolve_element
        self.assertIsNone(inspector.resolve_element("Nonexistent Quantum Widget"))

        # Focused element helper returns compact dict
        focused = inspector.get_focused_element()
        self.assertEqual(focused, {"name": "Search YouTube", "control_type": "Edit", "x": 460, "y": 55})

    def test_inspector_never_raises_on_provider_errors(self):
        def _boom(_t):
            raise RuntimeError("Access denied")

        inspector = UIAutomationInspector(element_provider=_boom, focused_provider=_boom)
        self.assertEqual(inspector.find_ui_elements("Search"), [])
        self.assertIsNone(inspector.resolve_element("Search"))
        self.assertIsNone(inspector.get_focused_element())

    def test_duplicate_targets_are_not_clicked_by_name(self):
        elements = [
            {"name": "Open", "control_type": "Button", "x": 100, "y": 100},
            {"name": "Open", "control_type": "Button", "x": 500, "y": 500},
        ]
        inspector = UIAutomationInspector(element_provider=lambda _t: elements)
        self.assertIsNone(inspector.resolve_element("Open"))
        self.assertEqual(len(inspector.find_ui_elements("Open")), 2)


class SafetyGuardTests(unittest.TestCase):
    def test_abort_interrupts_check_and_sleep(self):
        guard = SafetyGuard(mouse_takeover_enabled=False)
        guard.abort("Emergency halt")
        with self.assertRaisesRegex(AbortRequested, "Emergency halt"):
            guard.check()

        start = time.monotonic()
        with self.assertRaises(AbortRequested):
            guard.sleep_interruptible(5.0)
        self.assertLess(time.monotonic() - start, 0.5)

    def test_mouse_takeover_triggers_abort(self):
        cursor = {"pos": (500, 500)}
        guard = SafetyGuard(mouse_takeover_enabled=True, cursor_provider=lambda: cursor["pos"])
        guard.record_agent_cursor(500, 500)
        guard.check()  # Within threshold

        cursor["pos"] = (850, 500)  # User yanked mouse 350px away
        with self.assertRaisesRegex(AbortRequested, "Mouse takeover"):
            guard.check()
        self.assertTrue(guard.is_aborted)

    def test_blocks_unsafe_hotkeys_and_bad_coords(self):
        with self.assertRaises(SafetyViolation):
            SafetyGuard.validate_hotkey(["ctrl", "alt", "delete"])
        with self.assertRaises(SafetyViolation):
            SafetyGuard.validate_hotkey(["win", "l"])
        self.assertEqual(SafetyGuard.validate_hotkey(["Ctrl", "Shift", "T"]), ["ctrl", "shift", "t"])

        for bad in (-1, 1001, float("nan"), "500", True):
            with self.assertRaises(SafetyViolation):
                SafetyGuard.validate_norm_coord(bad)


class OSExecutorTests(unittest.TestCase):
    def _mock_executor(self, ui_elements=None, focused_element=None):
        guard = SafetyGuard(mouse_takeover_enabled=False)
        ctrl = MagicMock(spec=WindowsController)
        ctrl.safety = guard
        ctrl.click.return_value = (960, 540)
        ctrl.double_click.return_value = (960, 540)
        ctrl.right_click.return_value = (200, 300)
        ctrl.move.return_value = (100, 100)
        ctrl.drag.return_value = ((100, 100), (400, 400))
        ctrl.scroll.return_value = -5
        ctrl.type_text.return_value = 11
        ctrl.press_key.return_value = "enter"
        ctrl.hotkey.return_value = ["ctrl", "c"]
        ctrl.open_app.return_value = "Notepad"
        ctrl.open_url.return_value = "https://youtube.com"
        ctrl.focus_window.return_value = "Google Chrome"
        ctrl.list_windows.return_value = [{"title": "Google Chrome", "hwnd": 1}, {"title": "Notepad", "hwnd": 2}]
        ctrl.get_active_window.return_value = {"title": "Notepad", "hwnd": 2}
        ctrl.wait.return_value = 0.2
        default_elements = ui_elements if ui_elements is not None else [
            {"name": "Search YouTube", "control_type": "Edit", "x": 450, "y": 58, "width": 300, "height": 34},
            {"name": "Subscribe", "control_type": "Button", "x": 320, "y": 710, "width": 90, "height": 32},
            {"name": "Settings", "control_type": "MenuItem", "x": 920, "y": 48, "width": 60, "height": 28},
        ]
        inspector = UIAutomationInspector(
            element_provider=lambda _t: list(default_elements),
            focused_provider=lambda _t: focused_element,
        )
        points = []
        highlights = []
        clears = []
        executor = OSExecutor(
            controller=ctrl,
            safety=guard,
            on_action_point=lambda x, y, tool: points.append((x, y, tool)),
            on_highlight=lambda payload: highlights.append(payload),
            on_clear_highlights=lambda: clears.append(True),
            ui_inspector=inspector,
        )
        return executor, ctrl, guard, points, highlights, clears

    def test_dispatches_all_declared_tools_and_emits_points(self):
        executor, ctrl, _guard, points, _highlights, _clears = self._mock_executor()
        self.assertEqual(len(TOOL_DECLARATIONS), 23)
        declared_names = {tool["name"] for tool in TOOL_DECLARATIONS}
        self.assertIn("set_slider", declared_names)
        self.assertIn("highlight_screen", declared_names)
        self.assertIn("clear_highlights", declared_names)
        self.assertIn("find_ui_elements", declared_names)
        self.assertIn("maximize_window", declared_names)
        self.assertIn("click_element", declared_names)
        self.assertIn("setting_control", declared_names)
        self.assertIn("take_screenshot", declared_names)

        res = executor.execute("click", {"x": 500, "y": 500})
        self.assertTrue(res["ok"])
        self.assertEqual(points[-1], (500.0, 500.0, "click"))
        ctrl.click.assert_called_once_with(500, 500, button="left", clicks=1, before_press=ANY)

    def test_take_screenshot_saves_png_file(self):
        import tempfile
        from pathlib import Path
        from PIL import Image
        from backend.os_control.screen import ScreenCapture

        fake_screen = ScreenCapture(grabber=lambda: Image.new("RGB", (640, 360), (20, 30, 40)))
        with tempfile.TemporaryDirectory() as tmp:
            saved = fake_screen.save_screenshot(filename="unit-shot", directory=tmp)
            out_path = Path(saved["path"])
            self.assertTrue(out_path.exists())
            self.assertEqual(out_path.name, "unit-shot.png")
            self.assertEqual((saved["width"], saved["height"]), (640, 360))
            self.assertGreater(saved["size_bytes"], 0)

    def test_scroll_requires_target_and_reports_delivery_not_success(self):
        from unittest.mock import patch
        executor, ctrl, *_ = self._mock_executor()
        for args in ({"amount": -3}, {"amount": -3, "x": 500}, {"amount": 0, "x": 500, "y": 500}):
            self.assertFalse(executor.execute("scroll", args)["ok"])
        ctrl.scroll.assert_not_called()
        ctrl.scroll.return_value = -3
        with patch("backend.os_control.executor.trace") as monitor:
            result = executor.execute("scroll", {"amount": -3, "x": 500, "y": 600, "target_window": "Notepad"})
        self.assertTrue(result["ok"])
        self.assertFalse(result["effect_verified"])
        self.assertIn("not yet verified", result["detail"])
        ctrl.scroll.assert_called_once_with(-3, nx=500, ny=600)
        self.assertTrue(any(call.args[1] == "scroll_attempt" for call in monitor.call_args_list))

    def test_scroll_direction_needs_matching_texture(self):
        import numpy as np
        from backend.os_control.screen import vertical_motion
        base = np.random.default_rng(6).uniform(0, 255, (270, 480)).astype(np.float32)
        down = np.roll(base, -45, axis=0)
        self.assertTrue(vertical_motion(base, down, 500, 500, -3))
        self.assertTrue(vertical_motion(down, base, 500, 500, 3))
        self.assertFalse(vertical_motion(base, down, 500, 500, 3))
        self.assertFalse(vertical_motion(base, base + 20, 500, 500, 3))
        self.assertFalse(vertical_motion(base, base, 500, 500, -3))

    def test_only_compact_confirmed_target_auto_maximizes(self):
        executor, ctrl, *_ = self._mock_executor()
        ctrl.get_active_window.return_value = {"title": "Reader", "hwnd": 5}
        ctrl.open_app.return_value = "Reader"
        compact = dict(compact=True, can_maximize=True, state="restored")
        ctrl.window_layout.side_effect = [compact, dict(state="maximized"), compact]
        ctrl.maximize_window.return_value = True
        result = executor.execute("open_app", {"name": "Reader"})
        self.assertEqual(result["window_layout"]["state"], "maximized")
        ctrl.open_app.return_value = "Another app"
        executor.execute("open_app", {"name": "Another app"})
        ctrl.maximize_window.assert_called_once_with("Reader", compact_only=True)

    def test_scroll_reclaims_only_unique_exact_target_from_hud(self):
        ctrl = WindowsController(safety=SafetyGuard(mouse_takeover_enabled=False))
        ctrl.user32 = MagicMock()
        ctrl._hud_handle = lambda: 7
        ctrl.user32.GetForegroundWindow.return_value = 7
        window = {"title": "Project - Browser", "hwnd": 11, "minimized": False}
        ctrl.list_windows = MagicMock(return_value=[window])
        ctrl._force_focus_hwnd = MagicMock()
        ctrl.recover_scroll_focus("Browser")
        ctrl.recover_scroll_focus(window["title"])
        ctrl.list_windows.return_value = [window, dict(window, hwnd=12)]
        ctrl.recover_scroll_focus(window["title"])
        ctrl.user32.GetForegroundWindow.return_value = 15
        ctrl.list_windows.return_value = [window]
        ctrl.recover_scroll_focus(window["title"])
        ctrl._force_focus_hwnd.assert_called_once_with(11, window["title"])

    def test_hud_moves_only_when_owned_and_covering_target(self):
        from unittest.mock import patch
        ctrl = WindowsController(safety=SafetyGuard(mouse_takeover_enabled=False))
        ctrl.user32 = MagicMock()
        ctrl.get_screen_size = lambda: (1001, 1001)
        ctrl._window_pid = MagicMock(return_value=42)
        def bounds(hwnd, ptr):
            ptr._obj.left = ptr._obj.top = 400
            ptr._obj.right = ptr._obj.bottom = 600
            return True
        def work(action, length, ptr, flags):
            ptr._obj.right = ptr._obj.bottom = 1000
            return True
        ctrl.user32.GetWindowRect.side_effect = bounds
        ctrl.user32.SystemParametersInfoW.side_effect = work
        with patch.dict("os.environ", FLUX_UI_PID="42", FLUX_HUD_HWND="7"):
            self.assertFalse(ctrl.clear_hud(100, 100))
            self.assertTrue(ctrl.clear_hud(500, 500))
            ctrl._window_pid.return_value = 17
            self.assertFalse(ctrl.clear_hud(500, 500))
        ctrl.user32.SetWindowPos.assert_called_once_with(7, 0, 0, 0, 0, 0, 0x15)

    def test_scroll_wheel_direction_and_rejected_input(self):
        ctrl = WindowsController(safety=SafetyGuard(mouse_takeover_enabled=False))
        ctrl.user32 = MagicMock()
        ctrl.get_active_window = MagicMock(return_value={"hwnd": 17})
        ctrl.move = MagicMock(return_value=(400, 600))
        ctrl.get_cursor_pos = MagicMock(return_value=(400, 600))
        ctrl.validate_pointer_target = MagicMock()
        ctrl.user32.SendInput.return_value = 1
        self.assertEqual(ctrl.scroll(-3, 400, 600), -3)
        ctrl.move.assert_called_once_with(400, 600)
        self.assertEqual(ctrl.user32.SendInput.call_count, 3)
        events = ctrl.user32.SendInput.call_args.args[1]
        import ctypes
        self.assertEqual(ctypes.c_int32(events[0].mi.mouseData).value, -120)
        ctrl.user32.SendInput.return_value = 0
        with self.assertRaisesRegex(RuntimeError, "accepted 0/1"):
            ctrl.scroll(3, 400, 600)

    def test_click_stops_if_cursor_moves_after_positioning(self):
        ctrl = WindowsController(safety=SafetyGuard(mouse_takeover_enabled=False))
        ctrl.validate_pointer_target = MagicMock()
        ctrl.move = MagicMock(return_value=(500, 500))
        ctrl.get_cursor_pos = MagicMock(return_value=(510, 500))
        ctrl._send_inputs = MagicMock()
        with self.assertRaisesRegex(SafetyViolation, "Cursor moved"):
            ctrl.click(500, 500)
        ctrl._send_inputs.assert_not_called()

    def test_scroll_stops_if_cursor_moves_between_notches(self):
        ctrl = WindowsController(safety=SafetyGuard(mouse_takeover_enabled=False))
        ctrl.validate_pointer_target = MagicMock()
        ctrl.move = MagicMock(return_value=(500, 500))
        ctrl.get_cursor_pos = MagicMock(side_effect=[(500, 500), (510, 500)])
        ctrl._send_inputs = MagicMock()
        with self.assertRaisesRegex(SafetyViolation, "Cursor moved"):
            ctrl.scroll(-3, 500, 500)
        self.assertEqual(ctrl._send_inputs.call_count, 1)

    def test_unknown_readonly_and_protected_fields_block_editing_keys(self):
        field = dict(name="Editor", control_type="Edit", x=10, y=10, editable=True, is_password=False)
        for focus in (None, dict(field, editable=False), dict(field, is_password=True),
                      dict(field, name="OTP"), dict(field, is_password=None)):
            executor, ctrl, *_ = self._mock_executor(focused_element=focus)
            for name, args in [("type_text", {"text": "sample"}), ("press_key", {"key": "return"}),
                               ("hotkey", {"keys": ["ctrl", "v"]}), ("press_key", {"key": "x"}),
                               ("hotkey", {"keys": ["shift", "insert"]})]:
                self.assertFalse(executor.execute(name, args)["ok"])
            ctrl.type_text.assert_not_called()
            ctrl.hotkey.assert_not_called()
            ctrl.press_key.assert_not_called()

    def test_focus_changed_after_observation_blocks_first_raw_write(self):
        field = dict(name="Editor", control_type="Edit", x=10, y=10, editable=True, is_password=False)
        executor, ctrl, *_ = self._mock_executor(focused_element=field)
        executor.observe_input_focus(2)
        field["x"] = 100
        self.assertFalse(executor.execute("type_text", {"text": "sample"})["ok"])
        ctrl.type_text.assert_not_called()

    def test_dispatches_text_hotkey_and_windows(self):
        executor, ctrl, *_ = self._mock_executor(focused_element=dict(
            name="Editor", control_type="Edit", x=10, y=10, editable=True, is_password=False))
        res = executor.execute("type_text", {"text": "नमस्ते FLUX", "press_enter": True})
        self.assertTrue(res["ok"])
        ctrl.type_text.assert_called_once_with("नमस्ते FLUX", before_input=executor._check_input)
        ctrl.press_key.assert_called_once_with("enter")

        res = executor.execute("hotkey", {"keys": ["ctrl", "c"]})
        self.assertTrue(res["ok"])

        res = executor.execute("list_windows", {})
        self.assertTrue(res["ok"])
        self.assertEqual(res["windows"], ["Google Chrome", "Notepad"])

        bad = executor.execute("rm_rf_system", {})
        self.assertFalse(bad["ok"])
        self.assertIn("Unknown OS tool", bad["error"])

    def test_scroll_rejects_wrong_app(self):
        executor, ctrl, *_ = self._mock_executor()
        result = executor.execute("scroll", {"amount": -3, "x": 500, "y": 500, "target_window": "File Explorer"})
        self.assertFalse(result["ok"])
        ctrl.scroll.assert_not_called()

    def test_pointer_blocks_flux_and_occluded_targets(self):
        from unittest.mock import patch
        ctrl = WindowsController(safety=SafetyGuard(mouse_takeover_enabled=False))
        ctrl.get_screen_size = MagicMock(return_value=(1920, 1080))
        ctrl._window_at_pixel = MagicMock(return_value={"hwnd": 10, "foreground": 10, "pid": 123, "title": ""})
        ctrl.move = MagicMock()
        ctrl._send_inputs = MagicMock()
        with patch.dict("os.environ", {"FLUX_UI_PID": "123"}), patch("backend.os_control.windows_input.trace") as monitor:
            with self.assertRaisesRegex(SafetyViolation, "FLUX interface"):
                ctrl.click(500, 500)
            with self.assertRaisesRegex(SafetyViolation, "FLUX interface"):
                ctrl.scroll(-3, 500, 500)
            self.assertFalse(monitor.call_args.kwargs["meta"]["accepted"])
        ctrl._send_inputs.assert_not_called()
        ctrl.move.assert_not_called()
        ctrl._window_at_pixel.return_value = {"hwnd": 20, "foreground": 10, "pid": 321, "title": "Other"}
        with self.assertRaisesRegex(SafetyViolation, "outside the foreground"):
            ctrl.validate_pointer_target(500, 500)
        ctrl._window_at_pixel.return_value["foreground"] = 20
        ctrl.validate_pointer_target(500, 500)

    def test_named_click_rejects_moving_target(self):
        executor, ctrl, *_ = self._mock_executor()
        executor.ui_inspector.resolve_element = MagicMock(side_effect=[
            {"name": "Open", "control_type": "Button", "x": 100, "y": 200},
            {"name": "Open", "control_type": "Button", "x": 100, "y": 300},
        ])
        result = executor.execute("click_element", {"query": "Open"})
        self.assertFalse(result["ok"])
        self.assertIn("target changed", result["error"])
        ctrl.click.assert_not_called()

    def test_named_click_rejects_window_change_during_second_scan(self):
        executor, ctrl, *_ = self._mock_executor()
        ctrl.get_active_window.side_effect = [
            {"hwnd": 1, "title": "App"},
            {"hwnd": 1, "title": "App"},
            {"hwnd": 2, "title": "Other"},
            {"hwnd": 2, "title": "Other"},
        ]
        result = executor.execute("click_element", {"query": "Search YouTube"})
        self.assertFalse(result["ok"])
        ctrl.click.assert_not_called()

    def test_find_ui_elements_and_click_element_hit_miss_and_focused_element(self):
        focused = {"name": "Search YouTube", "control_type": "Edit", "x": 450, "y": 58,
                   "editable": True, "is_password": False}
        executor, ctrl, _guard, points, _highlights, _clears = self._mock_executor(focused_element=focused)

        # find_ui_elements returns ranked visible elements
        found = executor.execute("find_ui_elements", {"query": "Search", "limit": 10})
        self.assertTrue(found["ok"], found)
        self.assertEqual(found["count"], 1)
        self.assertEqual(found["elements"][0]["name"], "Search YouTube")
        self.assertEqual((found["elements"][0]["x"], found["elements"][0]["y"]), (450, 58))

        # click_element hit: emits on_action_point, clicks exact center, attaches focused_element
        hit = executor.execute("click_element", {"query": "Search YouTube", "clicks": 1})
        self.assertTrue(hit["ok"], hit)
        self.assertEqual(hit["element_name"], "Search YouTube")
        self.assertEqual(hit["control_type"], "Edit")
        self.assertEqual((hit["x"], hit["y"]), (450, 58))
        self.assertEqual(hit["focused_element"], focused)
        self.assertEqual(points[-1], (450.0, 58.0, "click_element"))
        ctrl.click.assert_called_once_with(450, 58, button="left", clicks=1, before_press=ANY)

        # click_element miss: returns ok=False with available_elements, does NOT click or emit point
        ctrl.click.reset_mock()
        points.clear()
        miss = executor.execute("click_element", {"query": "Nonexistent Button"})
        self.assertFalse(miss["ok"])
        self.assertIn("available_elements", miss)
        self.assertGreaterEqual(len(miss["available_elements"]), 3)
        self.assertEqual(miss["available_elements"][0]["name"], "Search YouTube")
        ctrl.click.assert_not_called()
        self.assertEqual(points, [])

        # Standard input tools also attach focused_element when available
        click_res = executor.execute("click", {"x": 450, "y": 58})
        self.assertTrue(click_res["ok"])
        self.assertEqual(click_res["focused_element"], focused)

        type_res = executor.execute("type_text", {"text": "lofi beats", "press_enter": True})
        self.assertTrue(type_res["ok"])
        self.assertEqual(type_res["focused_element"], focused)

        key_res = executor.execute("press_key", {"key": "enter"})
        self.assertTrue(key_res["ok"])
        self.assertEqual(key_res["focused_element"], focused)

    def test_highlight_screen_normal_clamping_and_clear_highlights(self):
        executor, ctrl, _guard, _points, highlights, clears = self._mock_executor()

        # Normal highlight with defaults
        res = executor.execute("highlight_screen", {"x": 420, "y": 310, "label": "Click Dark Mode"})
        self.assertTrue(res["ok"], res)
        self.assertEqual(len(highlights), 1)
        payload = highlights[-1]
        self.assertEqual(payload["x"], 420.0)
        self.assertEqual(payload["y"], 310.0)
        self.assertEqual(payload["label"], "Click Dark Mode")
        self.assertEqual(payload["width"], 110.0)
        self.assertEqual(payload["height"], 55.0)
        self.assertEqual(payload["duration"], 6.0)
        ctrl.click.assert_not_called()

        # Clamping width [30..500], height [24..400], duration [2..15]
        res_lo = executor.execute(
            "highlight_screen",
            {"x": 100, "y": 200, "label": "Too small", "width": 5, "height": 4, "duration": 0.5},
        )
        self.assertTrue(res_lo["ok"], res_lo)
        self.assertEqual(highlights[-1]["width"], 30.0)
        self.assertEqual(highlights[-1]["height"], 24.0)
        self.assertEqual(highlights[-1]["duration"], 2.0)

        res_hi = executor.execute(
            "highlight_screen",
            {"x": 900, "y": 800, "label": "Too big", "width": 999, "height": 999, "duration": 99},
        )
        self.assertTrue(res_hi["ok"], res_hi)
        self.assertEqual(highlights[-1]["width"], 500.0)
        self.assertEqual(highlights[-1]["height"], 400.0)
        self.assertEqual(highlights[-1]["duration"], 15.0)

        # Out-of-range x/y rejected
        bad = executor.execute("highlight_screen", {"x": 1200, "y": 500, "label": "Bad"})
        self.assertFalse(bad["ok"])

        # Clear highlights
        cleared = executor.execute("clear_highlights", {})
        self.assertTrue(cleared["ok"], cleared)
        self.assertEqual(len(clears), 1)

    def test_controller_rejects_shell_chars_and_unsafe_urls(self):
        guard = SafetyGuard(mouse_takeover_enabled=False)
        ctrl = WindowsController(safety=guard)
        with self.assertRaises(SafetyViolation):
            ctrl.open_app("notepad & calc")
        with self.assertRaises(SafetyViolation):
            ctrl.open_url("file:///C:/Windows/System32/cmd.exe")
        with self.assertRaises(SafetyViolation):
            ctrl.open_url("javascript:alert(1)")
        self.assertEqual(resolve_vk("enter"), 0x0D)
        self.assertEqual(resolve_vk("a"), ord("A"))

    def test_human_like_glide_and_separate_button_press_release(self):
        from backend.os_control.windows_input import MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP

        # Smooth eased path for long moves, empty for short moves
        self.assertEqual(WindowsController._glide_path(100, 100, 110, 105), [])
        pts = WindowsController._glide_path(100, 100, 900, 500)
        self.assertGreaterEqual(len(pts), 5)
        self.assertTrue(all(100 <= x <= 900 and 100 <= y <= 500 for x, y in pts))

        # click() sends separate DOWN and UP events, and guarantees UP even if aborted mid-hold
        safety = SafetyGuard(mouse_takeover_enabled=False)
        ctrl = WindowsController(safety=safety)
        ctrl.validate_pointer_target = MagicMock()
        ctrl.move = MagicMock(return_value=(500, 500))
        ctrl.get_cursor_pos = MagicMock(return_value=(500, 500))
        sent_flags = []
        ctrl._send_inputs = lambda items: sent_flags.append([int(it.mi.dwFlags) for it in items])
        safety.sleep_interruptible = lambda _s: None

        ctrl.click(500, 500)
        self.assertEqual(sent_flags, [[MOUSEEVENTF_LEFTDOWN], [MOUSEEVENTF_LEFTUP]])

        # Abort during button hold still releases the button
        sent_flags.clear()
        calls = {"n": 0}

        def abort_on_hold(_s):
            calls["n"] += 1
            if calls["n"] == 2:
                raise AbortRequested("stop")

        safety.sleep_interruptible = abort_on_hold
        with self.assertRaises(AbortRequested):
            ctrl.click(500, 500)
        self.assertEqual(sent_flags, [[MOUSEEVENTF_LEFTDOWN], [MOUSEEVENTF_LEFTUP]])

    def test_open_app_restores_already_minimized_window_and_focus_handles_lock(self):
        from backend.os_control.windows_input import SW_RESTORE, SW_SHOW

        safety = SafetyGuard(mouse_takeover_enabled=False)
        safety.sleep_interruptible = lambda _s: None
        ctrl = WindowsController(safety=safety)
        ctrl.user32 = MagicMock()
        ctrl.user32.IsIconic.return_value = True
        ctrl.user32.GetForegroundWindow.return_value = 999
        ctrl.user32.GetAncestor.return_value = 0

        # Simulate Windows foreground lock blocking direct SetForegroundWindow, then SwitchToThisWindow succeeding!
        fg_state = {"hwnd": 999, "title": "FLUX HUD"}

        def fake_switch(hwnd, _alt_tab):
            fg_state["hwnd"] = int(hwnd)
            fg_state["title"] = "Settings"

        ctrl.user32.SwitchToThisWindow.side_effect = fake_switch
        ctrl.get_active_window = lambda: dict(fg_state)
        ctrl.list_windows = MagicMock(return_value=[{"title": "Settings", "hwnd": 4242, "minimized": True}])

        res = ctrl.open_app("Settings")
        self.assertIn("Settings", res)
        self.assertIn("restored from minimized", res)
        ctrl.user32.ShowWindow.assert_any_call(4242, SW_RESTORE)
        ctrl.user32.SwitchToThisWindow.assert_called_once_with(4242, True)

        # Already-visible (non-minimized) window uses SW_SHOW instead of SW_RESTORE so maximized windows stay maximized.
        ctrl.user32.ShowWindow.reset_mock()
        ctrl.user32.IsIconic.return_value = False
        ctrl.focus_window("Settings")
        ctrl.user32.ShowWindow.assert_any_call(4242, SW_SHOW)

    def test_move_pixel_snaps_with_set_cursor_pos_when_sendinput_lags(self):
        safety = SafetyGuard(mouse_takeover_enabled=False)
        ctrl = WindowsController(safety=safety)
        ctrl.user32 = MagicMock()
        ctrl.get_screen_size = MagicMock(return_value=(1920, 1080))
        ctrl._send_inputs = MagicMock()

        pos = {"xy": (10, 10)}
        ctrl.get_cursor_pos = lambda: pos["xy"]

        def fake_set_cursor(x, y):
            pos["xy"] = (x, y)
            return True

        ctrl.user32.SetCursorPos.side_effect = fake_set_cursor
        ctrl._move_pixel(194, 402)
        ctrl.user32.SetCursorPos.assert_called_once_with(194, 402)
        self.assertEqual(safety._last_agent_cursor, (194, 402))


if __name__ == "__main__":
    unittest.main()
