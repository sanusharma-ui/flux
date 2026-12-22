"""Deterministic screen, UIA and input replays. Never send real desktop input."""

from unittest import TestCase
from unittest.mock import Mock, patch

from PIL import Image

from backend.os_control import OSExecutor, SafetyGuard, ScreenCapture, ScreenGrounder, UIAutomationInspector
from backend.browser_engine.browser_bridge import BrowserCdpBridge
from backend.os_control.observation import ObservationError, observe
from backend.os_control.ocr_grounder import WindowsOcrGrounder
from backend.os_control.windows_input import WindowsController


class ObservationTests(TestCase):
    def setUp(self):
        self.active = dict(hwnd=7, title="Form", bounds=(100, 100, 700, 500), display=(800, 600))
        self.ctrl = Mock(spec=WindowsController)
        self.ctrl.get_active_window.side_effect = lambda: dict(self.active)
        self.ctrl.click.return_value = (400, 300)
        self.image = Image.new("RGB", (800, 600), "navy")
        self.grab = Mock(side_effect=lambda: self.image)
        self.screen = ScreenCapture(grabber=self.grab)
        self.controls = []
        self.inspector = UIAutomationInspector(
            element_provider=lambda _: list(self.controls), focused_provider=lambda _: None,
            point_provider=lambda x, y: self.controls)
        self.executor = OSExecutor(controller=self.ctrl, safety=SafetyGuard(mouse_takeover_enabled=False),
                                   screen=self.screen, ui_inspector=self.inspector)
        self.grounder = ScreenGrounder(self.inspector, max_elements=5)

    def capture(self):
        return observe(self.executor, self.screen, self.grounder)

    def test_ocr_reads_the_only_raw_capture_before_grid(self):
        ocr = self.grounder.ocr_grounder = Mock()
        ocr.scan_image.return_value = []
        frame, snap = self.capture()
        self.grab.assert_called_once()
        ocr.scan_image.assert_called_once_with(self.image)
        self.assertEqual(snap.image_size, (frame.screen_width, frame.screen_height))
        self.assertIsNone(self.screen._last_view)

    def test_mixed_capture_invalidates_previous_map_and_pointer(self):
        self.executor.set_grounding(self.capture()[1])
        def move(_):
            self.active["bounds"] = (0, 0, 600, 400)
            return []
        self.inspector._element_provider = move
        with self.assertRaises(ObservationError):
            self.capture()
        self.assertIsNone(self.executor.grounding)
        self.assertFalse(self.executor.execute("click", dict(x=500, y=500))["ok"])
        self.ctrl.click.assert_not_called()

    def test_browser_document_switch_with_unchanged_title(self):
        bridge = self.grounder.browser_bridge = Mock()
        bridge.inspect_active_tab.side_effect = [("https://example.test/one", []),
                                                ("https://example.test/two", [])]
        with self.assertRaisesRegex(ObservationError, "document"):
            self.capture()

    def test_reload_at_same_url_after_capture_blocks_click(self):
        page = dict(url="https://example.test/", elements=[], document_id=1, focused=True)
        self.active["title"] = "Form - Chrome"
        self.grounder.browser_bridge = BrowserCdpBridge(page_provider=lambda _: page)
        self.executor.set_grounding(self.capture()[1])
        page["document_id"] = 2
        result = self.executor.execute("click", dict(x=500, y=500))
        self.assertFalse(result["ok"])
        self.ctrl.click.assert_not_called()

    def test_secondary_monitor_and_mismatched_geometry_are_rejected(self):
        for bounds in ((-800, 0, 0, 600), (800, 0, 1600, 600)):
            self.active["bounds"] = bounds
            with self.assertRaisesRegex(ObservationError, "Unsupported display"):
                self.capture()
        self.active.update(bounds=(100, 100, 700, 500), display=(1200, 900))
        with self.assertRaisesRegex(ObservationError, "dimensions"):
            self.capture()

    def test_window_crop_projects_to_primary_at_three_simulated_scales(self):
        for scale in (1, 1.25, 1.5):
            size = (int(800 * scale), int(600 * scale))
            bounds = tuple(int(n * scale) for n in (100, 100, 700, 500))
            self.active.update(bounds=bounds, display=size)
            self.image = Image.new("RGB", size)
            provider = Mock(return_value=[dict(name="Continue", x=250, y=750)])
            self.executor._ocr_grounder = WindowsOcrGrounder(ocr_provider=provider)
            match = self.executor._resolve_via_ocr("Continue")
            self.assertEqual(provider.call_args.args[0].size, (int(600 * scale), int(400 * scale)))
            self.assertAlmostEqual(match["x"], 312.5, delta=1)
            self.assertAlmostEqual(match["y"], 666.7, delta=1)

    def test_dense_map_reports_cap_and_label_probe(self):
        self.controls[:] = [dict(name=f"Item {i}", control_type="Button", x=i*45, y=250,
                                 width=30, height=20) for i in range(12)]
        self.grounder.ocr_grounder = Mock()
        dense = [dict(name=f"Footer {i}", x=100, y=i) for i in range(50)]
        provider = Mock(return_value=dense + [dict(name="Continue", x=500, y=500)])
        self.executor._ocr_grounder = WindowsOcrGrounder(ocr_provider=provider)
        self.inspector._point_provider = lambda x, y: [dict(name="Continue", control_type="Button")]
        events = []
        with patch("backend.telemetry._trace_sink", events.append):
            _, snap = self.capture()
            self.executor.set_grounding(snap)
            result = self.executor.execute("click_element", dict(query="Continue"))
        self.assertTrue(result["ok"], result)
        self.assertTrue(snap.truncated)
        self.assertEqual(len(snap.elements), 5)
        self.grounder.ocr_grounder.scan_image.assert_not_called()
        provider.assert_called_once()
        self.assertTrue(any(e["stage"] == "observation" and e["meta"]["truncated"] for e in events))
        self.assertTrue(any(e["stage"] == "target_probe" and e["meta"]["cropped"] for e in events))
