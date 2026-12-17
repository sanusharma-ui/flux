"""Unit tests for the Phase 2 Windows OS control engine, screen capture, and safety guard."""

import time
import unittest
from unittest.mock import MagicMock

from PIL import Image

from backend.os_control.executor import OSExecutor, TOOL_DECLARATIONS
from backend.os_control.safety import AbortRequested, SafetyGuard, SafetyViolation
from backend.os_control.screen import ScreenCapture, norm_to_pixel, pixel_to_norm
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
    def _mock_executor(self):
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
        points = []
        highlights = []
        clears = []
        executor = OSExecutor(
            controller=ctrl,
            safety=guard,
            on_action_point=lambda x, y, tool: points.append((x, y, tool)),
            on_highlight=lambda payload: highlights.append(payload),
            on_clear_highlights=lambda: clears.append(True),
        )
        return executor, ctrl, guard, points, highlights, clears

    def test_dispatches_all_declared_tools_and_emits_points(self):
        executor, ctrl, _guard, points, _highlights, _clears = self._mock_executor()
        self.assertEqual(len(TOOL_DECLARATIONS), 16)
        declared_names = {tool["name"] for tool in TOOL_DECLARATIONS}
        self.assertIn("highlight_screen", declared_names)
        self.assertIn("clear_highlights", declared_names)

        res = executor.execute("click", {"x": 500, "y": 500})
        self.assertTrue(res["ok"])
        self.assertEqual(points[-1], (500.0, 500.0, "click"))
        ctrl.click.assert_called_once_with(500, 500, button="left", clicks=1)

        res = executor.execute("type_text", {"text": "नमस्ते FLUX", "press_enter": True})
        self.assertTrue(res["ok"])
        ctrl.type_text.assert_called_once_with("नमस्ते FLUX", press_enter=True)

        res = executor.execute("hotkey", {"keys": ["ctrl", "c"]})
        self.assertTrue(res["ok"])

        res = executor.execute("list_windows", {})
        self.assertTrue(res["ok"])
        self.assertEqual(res["windows"], ["Google Chrome", "Notepad"])

        bad = executor.execute("rm_rf_system", {})
        self.assertFalse(bad["ok"])
        self.assertIn("Unknown OS tool", bad["error"])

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


if __name__ == "__main__":
    unittest.main()
