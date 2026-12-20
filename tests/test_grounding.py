"""Unit tests for Set-of-Mark grounding, click_id/type_into_id, OCR fallback, CDP bridge, and zoom/diff."""

import unittest
from unittest.mock import ANY, MagicMock

from PIL import Image

from backend.os_control import (
    BrowserCdpBridge,
    OSExecutor,
    SafetyGuard,
    ScreenCapture,
    ScreenGrounder,
    UIAutomationInspector,
    WindowsController,
    WindowsOcrGrounder,
    region_diff,
)
from backend.os_control.grounding import draw_marks, select_elements


class GroundingAndZoomTests(unittest.TestCase):
    def test_select_elements_dedupes_nested_and_sorts_reading_order(self):
        raw = [
            {"name": "Profile", "control_type": "Hyperlink", "x": 45, "y": 615, "width": 120, "height": 42},
            {"name": "Profile", "control_type": "Image", "x": 45, "y": 615, "width": 30, "height": 30},
            {"name": "Home", "control_type": "Hyperlink", "x": 45, "y": 190, "width": 120, "height": 42},
            {"name": "Search", "control_type": "Edit", "x": 480, "y": 55, "width": 300, "height": 32},
        ]
        selected = select_elements(raw, max_elements=20)
        names = [e["name"] for e in selected]
        self.assertEqual(names, ["Search", "Home", "Profile"])

    def test_draw_marks_annotates_image_without_changing_dimensions(self):
        inspector = UIAutomationInspector(
            element_provider=lambda _t: [
                {"name": "Profile", "control_type": "Hyperlink", "x": 50, "y": 600, "width": 100, "height": 40},
                {"name": "Search", "control_type": "Edit", "x": 500, "y": 60, "width": 280, "height": 34},
            ]
        )
        grounder = ScreenGrounder(inspector)
        snap = grounder.ground(hwnd=42, window_title="Instagram - Google Chrome")
        self.assertEqual(len(snap), 2)
        self.assertIn("[1]", snap.to_prompt_table())
        self.assertIn("Profile", snap.to_prompt_table())

        img = Image.new("RGB", (640, 360), (20, 20, 28))
        marked = draw_marks(img, snap.elements)
        self.assertEqual(marked.size, img.size)
        self.assertNotEqual(marked.tobytes(), img.tobytes())

    def test_ocr_fallback_runs_only_when_uia_sparse_and_cdp_enriches_browsers(self):
        sparse_inspector = UIAutomationInspector(element_provider=lambda _t: [])
        ocr_calls = {"n": 0}

        def fake_ocr(_img):
            ocr_calls["n"] += 1
            return [{"text": "Edit profile", "x": 200, "y": 120, "w": 110, "h": 30}]

        cdp = BrowserCdpBridge(
            page_provider=lambda title: {
                "url": "https://www.instagram.com/",
                "elements": [
                    {"name": "Profile", "control_type": "Hyperlink", "x": 45, "y": 615, "width": 120, "height": 40, "source": "cdp"}
                ],
            }
        )
        grounder = ScreenGrounder(
            sparse_inspector,
            ocr_grounder=WindowsOcrGrounder(ocr_provider=fake_ocr),
            browser_bridge=cdp,
        )
        snap = grounder.ground(
            hwnd=10,
            window_title="Instagram - Google Chrome",
            image=Image.new("RGB", (1000, 1000), (10, 10, 10)),
        )
        self.assertEqual(snap.current_url, "https://www.instagram.com/")
        self.assertEqual(ocr_calls["n"], 1)
        names = {el.name for el in snap.elements}
        self.assertIn("Profile", names)
        self.assertIn("Edit profile", names)

        # Non-browser window skips CDP
        snap_notepad = grounder.ground(hwnd=11, window_title="Untitled - Notepad")
        self.assertEqual(snap_notepad.current_url, "")

    def test_capture_zoom_and_region_diff(self):
        state = {"color": (20, 20, 20)}

        def grab():
            img = Image.new("RGB", (1000, 1000), state["color"])
            return img

        cap = ScreenCapture(max_edge=640, grabber=grab)
        f1 = cap.capture(draw_grid=True)
        f2 = cap.capture(draw_grid=True)
        self.assertAlmostEqual(region_diff(f1.gray, f2.gray, 500, 500), 0.0, places=2)

        state["color"] = (220, 220, 220)
        f3 = cap.capture(draw_grid=True)
        self.assertGreater(region_diff(f2.gray, f3.gray, 500, 500), 150.0)

        zoom_bytes, bounds = cap.capture_zoom(50, 600, width=200, height=200)
        self.assertTrue(zoom_bytes.startswith(b"\xff\xd8"))
        self.assertEqual(bounds[0], 0.0)
        self.assertEqual(bounds[2], 200.0)


class GroundedExecutorTests(unittest.TestCase):
    def _make_executor(self, elements, point_map=None):
        safety = SafetyGuard(mouse_takeover_enabled=False)
        ctrl = MagicMock(spec=WindowsController)
        ctrl.safety = safety
        ctrl.get_active_window.return_value = {"title": "Instagram - Google Chrome", "hwnd": 77}
        ctrl.click.return_value = (86, 664)
        ctrl.type_text.return_value = 7
        ctrl.hotkey.return_value = ["ctrl", "a"]
        ctrl.press_key.return_value = "backspace"

        inspector = UIAutomationInspector(
            element_provider=lambda _t: list(elements),
            point_provider=(lambda nx, ny: point_map.get((int(nx), int(ny)), [])) if point_map is not None else None,
        )
        points = []
        executor = OSExecutor(
            controller=ctrl,
            safety=safety,
            ui_inspector=inspector,
            on_action_point=lambda x, y, t: points.append((x, y, t)),
        )
        snap = ScreenGrounder(inspector).ground(hwnd=77, window_title="Instagram - Google Chrome")
        executor.set_grounding(snap)
        return executor, ctrl, points, snap

    def test_click_id_verifies_hit_test_and_rejects_occluded_or_window_change(self):
        elements = [
            {"name": "Profile", "control_type": "Hyperlink", "x": 45, "y": 615, "width": 120, "height": 40},
        ]
        point_map = {(45, 615): [{"name": "Profile", "control_type": "Hyperlink", "help": "", "automation_id": ""}]}
        executor, ctrl, points, _snap = self._make_executor(elements, point_map=point_map)

        res = executor.execute("click_id", {"id": 1})
        self.assertTrue(res["ok"], res)
        self.assertIn("verified by hit-test", res["detail"])
        self.assertEqual(points[-1], (45.0, 615.0, "click_id"))
        ctrl.click.assert_called_once_with(45.0, 615.0, button="left", clicks=1, before_press=ANY)

        executor.set_grounding(_snap)
        # Popup covers the element -> hit-test rejects click
        point_map[(45, 615)] = [{"name": "Turn on Notifications", "control_type": "Dialog", "help": "", "automation_id": ""}]
        blocked = executor.execute("click_id", {"id": 1})
        self.assertFalse(blocked["ok"])
        self.assertIn("no longer under", blocked["error"])

        # Foreground window changed -> rejects click
        ctrl.get_active_window.return_value = {"title": "Notepad", "hwnd": 99}
        win_changed = executor.execute("click_id", {"id": 1})
        self.assertFalse(win_changed["ok"])
        self.assertIn("window changed", win_changed["error"].lower())

    def test_type_into_id_clears_and_blocks_password_fields(self):
        elements = [
            {"name": "Search", "control_type": "Edit", "x": 300, "y": 100, "width": 200, "height": 30},
            {"name": "Password", "control_type": "Edit", "x": 300, "y": 200, "width": 200, "height": 30, "is_password": True},
        ]
        point_map = {
            (300, 100): [{"name": "Search", "control_type": "Edit", "help": "", "automation_id": ""}],
            (300, 200): [{"name": "Password", "control_type": "Edit", "help": "", "automation_id": ""}],
        }
        executor, ctrl, _points, _snap = self._make_executor(elements, point_map=point_map)

        res = executor.execute("type_into_id", {"id": 1, "text": "arijit", "clear_first": True, "press_enter": True})
        self.assertTrue(res["ok"], res)
        ctrl.hotkey.assert_called_once_with(["ctrl", "a"])
        ctrl.press_key.assert_called_once_with("backspace")
        ctrl.type_text.assert_called_once_with("arijit", press_enter=True)

        executor.set_grounding(_snap)
        pw_res = executor.execute("type_into_id", {"id": 2, "text": "secret123"})
        self.assertFalse(pw_res["ok"])
        self.assertIn("password", pw_res["error"].lower())

    def test_pointer_target_reports_flux_hud_bounds_when_occluded(self):
        from unittest.mock import patch
        from backend.os_control import SafetyViolation

        ctrl = WindowsController(safety=SafetyGuard(mouse_takeover_enabled=False))
        ctrl.get_screen_size = MagicMock(return_value=(1920, 1080))
        ctrl._window_at_pixel = MagicMock(return_value={
            "hwnd": 919318,
            "foreground": 131718,
            "pid": 32712,
            "title": "",
            "rect_norm": (390, 260, 590, 730),
        })
        with patch.dict("os.environ", {"FLUX_UI_PID": "32712"}):
            with self.assertRaisesRegex(SafetyViolation, r"FLUX interface.*covering x=390\.\.590, y=260\.\.730"):
                ctrl.validate_pointer_target(433, 532)

    def test_type_text_sends_one_char_per_send_input_call(self):
        safety = SafetyGuard(mouse_takeover_enabled=False)
        ctrl = WindowsController(safety=safety)
        sent_batches = []
        ctrl._send_inputs = lambda items: sent_batches.append(len(items))
        safety.sleep_interruptible = lambda _s: None

        count = ctrl.type_text("Hello!", press_enter=False)
        self.assertEqual(count, 6)
        # Each ASCII char is exactly 1 keydown + 1 keyup (2 INPUT structs) in its own SendInput call.
        self.assertEqual(sent_batches, [2, 2, 2, 2, 2, 2])

    def test_alt_f4_reports_save_confirmation_dialog_buttons(self):
        elements = [
            {"name": "Save", "control_type": "Button", "x": 450, "y": 470, "width": 80, "height": 32},
            {"name": "Don't save", "control_type": "Button", "x": 579, "y": 470, "width": 95, "height": 32},
            {"name": "Cancel", "control_type": "Button", "x": 690, "y": 470, "width": 80, "height": 32},
        ]
        executor, ctrl, _points, _snap = self._make_executor(elements)
        ctrl.hotkey.return_value = ["alt", "f4"]

        res = executor.execute("hotkey", {"keys": ["alt", "f4"]})
        self.assertTrue(res["ok"], res)
        self.assertTrue(res.get("dialog_detected"))
        self.assertIn("Don't save", res.get("visible_buttons", []))
        self.assertIn("Save", res.get("visible_buttons", []))

    def test_scroll_accepts_partial_browser_title_and_rejects_wrong_app(self):
        executor, ctrl, _points, _snap = self._make_executor([])
        ctrl.get_active_window.return_value = {
            "title": "(5) Arijit Singh Best Songs - YouTube - Google Chrome",
            "hwnd": 77,
        }
        ctrl.scroll.return_value = -6

        ok1 = executor.execute("scroll", {"target_window": "YouTube", "x": 500, "y": 500, "amount": -6})
        self.assertTrue(ok1["ok"], ok1)
        ok2 = executor.execute("scroll", {"target_window": "YouTube - Google Chrome", "x": 500, "y": 500, "amount": -6})
        self.assertTrue(ok2["ok"], ok2)

        bad = executor.execute("scroll", {"target_window": "File Explorer", "x": 500, "y": 500, "amount": -6})
        self.assertFalse(bad["ok"])
        self.assertIn("YouTube - Google Chrome", bad["error"])

    def test_same_process_sibling_window_click_allowed_while_other_app_blocked(self):
        from backend.os_control import SafetyViolation

        ctrl = WindowsController(safety=SafetyGuard(mouse_takeover_enabled=False))
        ctrl.get_screen_size = MagicMock(return_value=(1920, 1080))
        # Chrome main window (hwnd=500, pid=24844) while Chrome Google One-Tap popup (hwnd=1312606, pid=24844) is foreground
        ctrl._window_at_pixel = MagicMock(return_value={
            "hwnd": 500,
            "foreground": 1312606,
            "pid": 24844,
            "foreground_pid": 24844,
            "title": "ChatGPT - Google Chrome",
        })
        ctrl.validate_pointer_target(800, 120)  # Must succeed

        # Different process (pid=9999) is still blocked
        ctrl._window_at_pixel.return_value["pid"] = 9999
        with self.assertRaisesRegex(SafetyViolation, "outside the foreground"):
            ctrl.validate_pointer_target(800, 120)

    def test_click_element_falls_back_to_ocr_when_uia_misses_target(self):
        safety = SafetyGuard(mouse_takeover_enabled=False)
        ctrl = MagicMock(spec=WindowsController)
        ctrl.safety = safety
        ctrl.get_active_window.return_value = {"title": "ChatGPT - Google Chrome", "hwnd": 77}
        ctrl.click.return_value = (1536, 108)

        # UIA only sees the tiny One-Tap popup (missing "Log in")
        inspector = UIAutomationInspector(
            element_provider=lambda _t: [
                {"name": "Continue as Sanu", "control_type": "Button", "x": 849, "y": 287, "width": 200, "height": 40},
            ]
        )
        ocr = WindowsOcrGrounder(
            ocr_provider=lambda _img: [{"text": "Log in", "x": 770, "y": 85, "w": 60, "h": 30}]
        )
        screen = ScreenCapture(max_edge=640, grabber=lambda: Image.new("RGB", (1000, 1000), (15, 15, 15)))
        executor = OSExecutor(controller=ctrl, safety=safety, ui_inspector=inspector, ocr_grounder=ocr, screen=screen)

        res = executor.execute("click_element", {"query": "Log in"})
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["element_name"], "Log in")
        self.assertEqual(res["control_type"], "Text (OCR)")
        ctrl.click.assert_called_once()


if __name__ == "__main__":
    unittest.main()
