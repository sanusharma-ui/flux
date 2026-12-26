"""Exercise the actual press boundary without sending Windows input."""
from unittest import TestCase
from unittest.mock import Mock

from PIL import Image, ImageDraw

from backend.os_control.executor import OSExecutor
from backend.os_control.grounding import GroundedElement, GroundingSnapshot
from backend.os_control.safety import AbortRequested, SafetyGuard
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

    def bind_rendered(self, role, draw_control, **fields):
        image = Image.new("RGB", (1001, 1001), "white")
        draw_control(ImageDraw.Draw(image))
        screen = ScreenCapture(grabber=lambda: image)
        screen.capture()
        self.executor = self.executor.for_screen(screen)
        target = GroundedElement(1, "Primary item", role, 500, 500, 300, 80, **fields)
        self.hit = [vars(target).copy()]
        self.inspector._element_provider = lambda _: self.hit
        self.executor.set_grounding(GroundingSnapshot((target,), hwnd=7))
        self.ctrl.get_cursor_pos.side_effect = lambda: self.ctrl.move.return_value
        return self.executor.grounding

    def test_link_title_above_or_below_empty_center_and_distinct_retry(self):
        for top in [465, 519]:
            def render(draw):
                draw.text((365, top), "Primary item", fill="black")
            snap = self.bind_rendered("Hyperlink", render)
            first = self.executor.execute("click_id", {"id": 1})
            self.assertTrue(first["ok"], first)
            self.assertTrue(top <= first["y"] <= top + 16, first)
            self.executor.set_grounding(snap)
            retry = self.executor.execute("click_element", {"query": "Primary item"})
            self.assertTrue(retry["ok"], retry)
            self.assertNotEqual((first["x"], first["y"]), (retry["x"], retry["y"]))
            self.executor.set_grounding(snap)
            self.assertTrue(self.executor.execute("click_id", {"id": 1})["retry_blocked"])

    def test_wide_checkbox_hits_square_and_unknown_state_cannot_retoggle(self):
        snap = self.bind_rendered("CheckBox", lambda draw: draw.rectangle((358, 491, 376, 509), outline="black"))
        first = self.executor.execute("click_element", {"query": "Primary item"})
        self.assertTrue(first["ok"], first)
        self.assertAlmostEqual(first["x"], 367)
        self.executor.set_grounding(snap)
        self.assertTrue(self.executor.execute("click_id", {"id": 1})["retry_blocked"])
        self.assertEqual(self.flags, [MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP])

    def test_checkbox_changed_on_hover_is_never_pressed(self):
        self.bind_rendered("CheckBox", lambda draw: None, state="off")
        def change(*args):
            self.hit[0]["state"] = "on"
            return (500, 500)
        self.ctrl.move.side_effect = change
        self.assertFalse(self.executor.execute("click_id", {"id": 1})["ok"])
        self.assertFalse(self.flags)

    def test_small_checkbox_retry_requires_unchanged_readback_and_new_point(self):
        box = GroundedElement(1, "Mark", "CheckBox", 500, 500, 10, 16, state="off")
        self.hit = [vars(box).copy()]
        self.inspector._element_provider = lambda _: self.hit
        snap = GroundingSnapshot((box,), hwnd=7)
        self.executor.set_grounding(snap)
        first = self.executor.execute("click_id", {"id": 1})
        self.assertEqual(first["unchanged_state"], "off")
        self.executor.set_grounding(snap)
        retry = self.executor.execute("click_id", {"id": 1})
        self.assertTrue(retry["ok"], retry)
        self.assertTrue(495 < retry["x"] < 505 and retry["x"] != 500)
        self.executor.set_grounding(snap)
        self.assertTrue(self.executor.execute("click_id", {"id": 1})["retry_blocked"])
        self.assertEqual(len(self.flags), 4)

    def test_hud_cannot_receive_task_input(self):
        self.executor.set_grounding(GroundingSnapshot(hwnd=7, window_title="FLUX HUD"))
        result = self.executor.execute("click", {"x": 500, "y": 500})
        self.assertIn("focus", result["error"])
        self.assertFalse(self.flags)

    def test_exact_hit_and_used_map(self):
        self.assertTrue(self.executor.execute("click_id", {"id": 1})["ok"])
        self.assertFalse(self.executor.execute("click_id", {"id": 1})["ok"])
        self.assertEqual(self.flags, [MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP])

    def test_stop_mid_text_prevents_remaining_keys_and_enter(self):
        self.inspector._focused_provider = lambda _: dict(
            name="Subject", control_type="Edit", x=500, y=500, editable=True, is_password=False)
        sent = []
        def stop(inputs):
            sent.append(inputs)
            self.ctrl.safety.abort("Stop")
        self.ctrl._send_inputs = stop
        with self.assertRaises(AbortRequested):
            self.executor.execute("type_text", {"text": "ab", "press_enter": True})
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0].ki.wScan, ord("a"))

    def test_window_change_blocks_embedded_enter(self):
        self.inspector._focused_provider = lambda _: dict(
            name="Subject", control_type="Edit", x=500, y=500, editable=True, is_password=False)
        sent = []
        def switch(inputs):
            sent.append(inputs)
            self.ctrl.get_active_window.return_value = {"hwnd": 8, "title": "Demo"}
        self.ctrl._send_inputs = switch
        result = self.executor.execute("type_text", {"text": "a\nb"})
        self.assertFalse(result["ok"])
        self.assertEqual(len(sent), 1)

    def test_conflicting_labels(self):
        for name, actual, source in [("Subscribe", "Unsubscribe", "uia"),
                                     ("Save", "Cancel", "ocr"), ("Save", "Cancel", "cdp")]:
            self.bind(name, source)
            self.hit = [{"name": actual, "control_type": "Button" if source == "uia" else "Text"}]
            self.assertFalse(self.executor.execute("click_id", {"id": 1})["ok"])
        self.assertFalse(self.flags)

    def test_occluding_dialog_never_receives_the_background_click(self):
        self.hit = [dict(name="Save", control_type="Button", dialog="New dialog")]
        for tool in ("click", "click_id"):
            self.bind("Save")
            self.assertFalse(self.executor.execute(tool, dict(id=1, x=500, y=500))["ok"])
        self.assertFalse(self.flags)

    def test_no_hit_and_no_scan(self):
        self.hit = []
        self.assertFalse(self.executor.execute("click_id", {"id": 1})["ok"])
        self.assertFalse(self.flags)

    def test_hover_changes_target(self):
        for tool in ("click_id", "click", "right_click", "double_click", "type_into_id"):
            role = "Edit" if tool == "type_into_id" else "Button"
            self.executor.set_grounding(GroundingSnapshot(
                (GroundedElement(1, "Save", role, 500, 500, 30, 20),), hwnd=7))
            self.hit = [{"name": "Save", "control_type": role}]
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

    def test_partial_uia_match_allows_exact_ocr_probe_only_with_matching_button(self):
        self.inspector._element_provider = lambda _: [
            dict(name="Continue with Google", control_type="Button", x=500, y=300, width=120, height=40)
        ]
        self.executor._screen = Mock()
        self.executor._ocr_grounder = Mock()
        label = dict(name="Continue", x=500, y=500)
        self.executor._ocr_grounder.scan_image.return_value = [label]
        args = {"query": "Continue"}
        self.assertFalse(self.executor.execute("click_element", args)["ok"])
        self.ctrl.move.assert_not_called()
        self.hit = [dict(label, control_type="Button")]
        self.executor._ocr_grounder.scan_image.return_value = [label, dict(label, y=510)]
        self.assertFalse(self.executor.execute("click_element", args)["ok"])
        self.assertFalse(self.flags)
        self.executor._ocr_grounder.scan_image.return_value = [label]
        result = self.executor.execute("click_element", args)
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.flags, [MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP])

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

    def test_hover_help_and_parent_changes_are_harmless(self):
        def hover(*_):
            self.hit = [dict(self.hit[0], help="New tooltip"), {"control_type": "Pane", "name": "Sidebar"}]
            return 500, 500
        self.ctrl.move.side_effect = hover
        self.assertTrue(self.executor.execute("click_id", {"id": 1})["ok"])
        self.assertEqual(self.flags, [MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP])

    def test_same_name_different_automation_id_is_rejected(self):
        self.hit[0]["automation_id"] = "first"
        def hover(*_):
            self.hit[0]["automation_id"] = "second"
            return 500, 500
        self.ctrl.move.side_effect = hover
        self.assertFalse(self.executor.execute("click_id", {"id": 1})["ok"])
        self.assertFalse(self.flags)

    def test_drift_requires_same_control_and_interior(self):
        self.ctrl.get_screen_size = Mock(return_value=(1001, 1001))
        self.ctrl.get_cursor_pos.return_value = (502, 500)
        self.assertTrue(self.executor.execute("click", {"x": 500, "y": 500})["ok"])
        self.flags.clear()
        tiny = GroundedElement(2, "Save", "Button", 500, 500, 4, 20)
        self.executor.set_grounding(GroundingSnapshot((tiny,), hwnd=7))
        self.assertFalse(self.executor.execute("click_id", {"id": 2})["ok"])
        self.assertFalse(self.flags)

    def test_unique_exact_label_can_resolve_across_action_roles(self):
        self.hit = [dict(name="Export", control_type="Hyperlink", x=500, y=500, width=50, height=25)]
        self.inspector._element_provider = lambda _: self.hit
        result = self.executor.execute("click_element", {"query": "Export", "control_type": "Button"})
        self.assertTrue(result["ok"], result)
        self.flags.clear()
        self.inspector._element_provider = lambda _: [self.hit[0], dict(self.hit[0], x=300)]
        result = self.executor.execute("click_element", {"query": "Export", "control_type": "Button"})
        self.assertFalse(result["ok"])
        self.assertFalse(self.flags)

    def test_exact_link_beats_partial_button(self):
        link = dict(name="Export", control_type="Hyperlink", x=500, y=500, width=50, height=25)
        self.hit = [link]
        self.inspector._element_provider = lambda _: [link, dict(link, name="Export all", control_type="Button", x=700)]
        result = self.executor.execute("click_element", {"query": "Export", "control_type": "Button"})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["control_type"], "Hyperlink")

    def test_named_row_avoids_nested_button_and_checks_hover(self):
        row = dict(name="Projects", control_type="ListItem", x=500, y=500, width=200, height=35)
        self.inspector._element_provider = lambda _: [row]
        self.inspector._point_provider = lambda x, y: [row] if x < 480 else self.hit
        result = self.executor.execute("click_element", {"query": "Projects"})
        self.assertTrue(result["ok"], result)
        self.assertTrue(400 < result["x"] < 480)
        self.assertEqual(self.flags, [MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP])
        self.flags.clear()
        def cover(*args):
            self.inspector._point_provider = lambda x, y: self.hit
            return 500, 500
        self.ctrl.move.side_effect = cover
        self.assertFalse(self.executor.execute("click_element", {"query": "Projects"})["ok"])
        self.assertFalse(self.flags)

    def test_deep_search_result_survives_named_and_container_checks(self):
        row = dict(name="Reports", control_type="Hyperlink", x=500, y=500, width=80, height=30)
        self.inspector._element_provider = lambda timeout: [row] if timeout >= 0.7 else []
        self.hit = [dict(name="Demo", control_type="Document")]
        found = self.executor.execute("find_ui_elements", {"query": "Reports"})
        self.assertEqual(found["exact_count"], 1)
        result = self.executor.execute("click_element", {"query": "Reports"})
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.flags, [MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP])

    def test_late_exact_label_requires_stable_second_read(self):
        button = dict(self.hit[0], x=500, y=500, width=40, height=25)
        for final, expected in [([button], True), ([dict(button, x=600)], False),
                                ([button, dict(button, x=600)], False)]:
            with self.subTest(final=final):
                self.flags.clear()
                scans = iter([[], [button], final])
                self.inspector._element_provider = lambda _: next(scans)
                result = self.executor.execute("click_element", {"query": "Save"})
                self.assertEqual(result["ok"], expected, result)
                self.assertEqual(bool(self.flags), expected)

    def test_wide_row_uses_verified_interior_not_covering_preview(self):
        row = GroundedElement(1, "unread, Workshop , Details", "DataItem", 500, 500, 500, 32)
        self.executor.set_grounding(GroundingSnapshot((row,), hwnd=7))
        self.inspector._point_provider = lambda x, y: (
            [vars(row)] if 380 < x < 420 else [dict(name="Editor preview", control_type="TabItem")])
        self.ctrl.move.return_value = (400, 500)
        self.ctrl.get_cursor_pos.return_value = (400, 500)
        result = self.executor.execute("click_id", {"id": 1})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["x"], 400)
        self.assertEqual(self.flags, [MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP])

    def test_small_layout_jitter_uses_fresh_center(self):
        original = dict(self.hit[0], x=498, y=500, width=40, height=25)
        self.inspector.resolve_element = Mock(side_effect=[original, dict(original, x=500)])
        result = self.executor.execute("click_element", {"query": "Save"})
        self.assertTrue(result["ok"], result)
        self.ctrl.move.assert_called_once_with(500, 500)

    def test_duration_suffix_only_for_unique_hyperlink(self):
        title = "A guide to the night sky"
        self.hit = [dict(name=title + " 8 minutes, 20 seconds", control_type="Hyperlink",
                         x=500, y=500, width=200, height=40)]
        self.inspector._element_provider = lambda _: self.hit
        result = self.executor.execute("click_element", {"query": title, "control_type": "Hyperlink"})
        self.assertTrue(result["ok"], result)
        self.flags.clear()
        self.inspector._element_provider = lambda _: self.hit + [
            dict(self.hit[0], name=title + " 1 minute, 15 seconds", y=200)]
        self.assertFalse(self.executor.execute("click_element", {"query": title})["ok"])
        self.assertFalse(self.flags)

    def test_loading_button_must_match_frame_before_move_and_after_hover(self):
        container = [{"control_type": "Group"}]
        self.inspector.elements_at_point = Mock(side_effect=[container, self.hit, self.hit])
        self.assertTrue(self.executor.execute("click", {"x": 500, "y": 500})["ok"])
        self.bind("Save")
        self.inspector.elements_at_point = Mock(side_effect=[
            container, [{"control_type": "Button", "name": "Delete"}]
        ])
        self.assertFalse(self.executor.execute("click", {"x": 500, "y": 500})["ok"])
        self.assertEqual(self.flags, [MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP])

    def test_hover_repaint_must_restore_original_identity(self):
        identity = list(self.hit)
        self.inspector.elements_at_point = Mock(side_effect=[identity, identity, [], identity])
        self.assertTrue(self.executor.execute("click_id", {"id": 1})["ok"])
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

    def test_winui_group_wrapper_allows_verified_click_across_tools(self):
        card = dict(name="Colors", control_type="Button", x=500, y=500, width=260, height=64)
        self.inspector._element_provider = lambda _: [card]

        # 1) Leaf Text inside Group wrapper inside Button ancestor (typical WinUI 3 Settings card)
        self.hit = [
            {"name": "Accent color, transparency", "control_type": "Text"},
            {"name": "", "control_type": "Group"},
            {"name": "Colors", "control_type": "Button"},
        ]
        self.executor.set_grounding(GroundingSnapshot((GroundedElement(1, "Colors", "Button", 500, 500, 260, 64),), hwnd=7))
        self.assertTrue(self.executor.execute("click_id", {"id": 1})["ok"])
        self.flags.clear()

        # 2) Pure Group/Pane container hit from ElementFromPoint confirmed by fresh UIA scan
        self.hit = [{"name": "", "control_type": "Group"}]
        self.executor.set_grounding(GroundingSnapshot((GroundedElement(2, "Colors", "Button", 500, 500, 260, 64),), hwnd=7))
        self.assertTrue(self.executor.execute("click_id", {"id": 2})["ok"])
        self.flags.clear()
        self.executor.set_grounding(GroundingSnapshot((GroundedElement(3, "Colors", "Button", 500, 500, 260, 64),), hwnd=7))
        self.assertTrue(self.executor.execute("click", {"x": 500, "y": 500})["ok"])
        self.flags.clear()
        self.assertTrue(self.executor.execute("click_element", {"query": "Colors"})["ok"])
        self.assertEqual(self.flags, [MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP])

    def test_composite_row_prefix_matches_unique_chat_row_only(self):
        row = dict(name="Yash, 8:01 PM, Hello bhai", control_type="ListItem", x=500, y=500, width=240, height=56)
        self.inspector._element_provider = lambda _: [row]
        self.hit = [{"name": "", "control_type": "Group"}, {"name": row["name"], "control_type": "ListItem"}]
        res = self.executor.execute("click_element", {"query": "Yash"})
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.flags, [MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP])

        # Ambiguous duplicate rows with the same prefix must still be rejected
        self.flags.clear()
        row2 = dict(name="Yash, Yesterday, Ok", control_type="ListItem", x=500, y=600, width=240, height=56)
        self.inspector._element_provider = lambda _: [row, row2]
        self.assertFalse(self.executor.execute("click_element", {"query": "Yash"})["ok"])
        self.assertFalse(self.flags)
