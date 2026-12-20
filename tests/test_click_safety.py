"""Exercise the actual press boundary without sending Windows input."""
from unittest import TestCase
from unittest.mock import Mock

from PIL import Image

from backend.os_control.executor import OSExecutor
from backend.os_control.grounding import GroundedElement, GroundingSnapshot
from backend.os_control.safety import SafetyGuard
from backend.os_control.screen import ScreenCapture
from backend.os_control.ui_automation import UIAutomationInspector
from backend.os_control.windows_input import WindowsController, MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP


class ClickSafetyTests(TestCase):
    def setUp(self):
        safety = SafetyGuard(mouse_takeover_enabled=False)
        safety.sleep_interruptible = lambda _: None
        self.ctrl = WindowsController(safety=safety)
        self.ctrl.get_active_window = Mock(return_value={"hwnd": 7, "title": "Demo"})
        self.ctrl.move = Mock(return_value=(500, 500))
        self.ctrl.validate_pointer_target = Mock()
        self.ctrl.get_cursor_pos = Mock(return_value=(500, 500))
        self.flags = []
        self.ctrl._send_inputs = lambda inputs: self.flags.extend(i.mi.dwFlags for i in inputs)
        self.hit = [{"name": "Save", "control_type": "Button"}]
        self.inspector = UIAutomationInspector(element_provider=lambda _: [],
                                               point_provider=lambda x, y: self.hit)
        self.executor = OSExecutor(controller=self.ctrl, ui_inspector=self.inspector)
        self.bind("Save")

    def bind(self, name, source="uia"):
        el = GroundedElement(1, name, "Button", 500, 500, 30, 20, source=source)
        self.executor.set_grounding(GroundingSnapshot((el,), hwnd=7))

    def test_exact_hit_and_used_map(self):
        self.assertTrue(self.executor.execute("click_id", {"id": 1})["ok"])
        self.assertFalse(self.executor.execute("click_id", {"id": 1})["ok"])
        self.assertEqual(self.flags, [MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP])

    def test_conflicting_labels(self):
        for name, actual, source in [("Subscribe", "Unsubscribe", "uia"),
                                     ("Save", "Cancel", "ocr"), ("Save", "Cancel", "cdp")]:
            self.bind(name, source)
            self.hit = [{"name": actual, "control_type": "Button" if source == "uia" else "Text"}]
            self.assertFalse(self.executor.execute("click_id", {"id": 1})["ok"])
        self.assertFalse(self.flags)

    def test_no_hit_and_no_scan(self):
        self.hit = []
        self.assertFalse(self.executor.execute("click_id", {"id": 1})["ok"])
        self.assertFalse(self.flags)

    def test_hover_changes_target(self):
        for tool in ("click_id", "click", "right_click", "double_click", "type_into_id"):
            self.bind("Save")
            self.hit = [{"name": "Save", "control_type": "Button"}]
            self.ctrl.move.side_effect = self.replace_button
            result = self.executor.execute(tool, {"id": 1, "x": 500, "y": 500, "text": "test"})
            self.assertFalse(result["ok"], result)
            self.assertIn("hover", result["error"])
        self.assertFalse(self.flags)

    def replace_button(self, *_):
        self.hit = [{"name": "Cancel", "control_type": "Button"}]
        return 500, 500

    def test_named_target_requires_exact_label(self):
        self.inspector.resolve_element = Mock(return_value=dict(
            name="Save As", control_type="Button", x=500, y=500))
        self.assertFalse(self.executor.execute("click_element", {"query": "Save"})["ok"])
        self.ctrl.move.assert_not_called()

    def test_window_switch_during_glide(self):
        def switch(*_):
            self.ctrl.get_active_window.return_value = {"hwnd": 8}
            return 500, 500
        self.ctrl.move.side_effect = switch
        self.assertFalse(self.executor.execute("click_id", {"id": 1})["ok"])
        self.assertFalse(self.flags)

    def test_second_press_is_checked_too(self):
        def send(items):
            self.flags.extend(i.mi.dwFlags for i in items)
            self.replace_button()
        self.ctrl._send_inputs = send
        self.assertFalse(self.executor.execute("double_click", {"x": 500, "y": 500})["ok"])
        self.assertEqual(self.flags, [MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP])

    def test_custom_icon_changes_since_capture(self):
        self.hit = []
        img = Image.new("RGB", (100, 100))
        img.putpixel((50, 50), (255, 255, 255))
        screen = ScreenCapture(grabber=lambda: img)
        self.executor._screen = screen
        screen.capture()
        self.assertTrue(screen.unchanged_detail(500, 500))
        img.putpixel((50, 50), (0, 0, 0))
        self.assertFalse(self.executor.execute("click", {"x": 500, "y": 500})["ok"])
        self.assertFalse(self.flags)
