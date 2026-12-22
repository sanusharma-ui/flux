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
    def test_dialog_scope_and_equal_labels(self):
        button = dict(name="Continue", control_type="Button", x=120, y=410, width=80, height=25)
        dialog = dict(button, dialog="Registration", automation_id="confirm", x=530)
        elements = [button, dialog, dict(dialog, x=620, enabled=False)]
        inspector = UIAutomationInspector(element_provider=lambda _: elements)
        self.assertEqual(inspector.resolve_element("Continue")["x"], 530)
        snap = ScreenGrounder(inspector).ground()
        self.assertEqual([el.x for el in snap.elements], [530])
        self.assertEqual(snap.elements[0].automation_id, "confirm")
        elements.append(dict(dialog, x=300, control_type="Hyperlink"))
        self.assertIsNone(inspector.resolve_element("Continue"))

    def test_overlapping_actions_keep_role_and_identity(self):
        el = dict(name="Continue", control_type="Button", x=120, y=410, width=80, height=25)
        self.assertEqual(len(select_elements([el, dict(el, control_type="Hyperlink")], 20)), 2)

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
                "document_id": 1,
                "focused": True,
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

    def test_focus_moves_before_clear_or_submit(self):
        field = dict(name="Email", control_type="Edit", x=300, y=100, width=200, height=30,
                     is_password=False, editable=True)
        other = dict(field, name="Other")
        for switch in ("click", "type_text"):
            executor, ctrl, *_ = self._make_executor([field], {(300, 100): [field]})
            current = [field]
            executor.ui_inspector._focused_provider = lambda _: current[0]
            def change(*args, **kwargs):
                current[0] = other
                return (300, 100) if switch == "click" else 2
            getattr(ctrl, switch).side_effect = change
            res = executor.execute("type_into_id", {"id": 1, "text": "hi", "clear_first": True, "press_enter": True})
            self.assertFalse(res["ok"], res)
            if switch == "click":
                ctrl.hotkey.assert_not_called()
                ctrl.type_text.assert_not_called()
            else:
                ctrl.type_text.assert_called_once()
                self.assertFalse(ctrl.type_text.call_args.kwargs.get("press_enter"))
            self.assertNotIn(("enter",), [c.args for c in ctrl.press_key.call_args_list])

    def test_resized_search_field_must_retain_its_windows_identity(self):
        field = dict(name="Search", control_type="ComboBox", x=453, y=427, width=300, height=30,
                     runtime_id=(7, 91), is_password=False, editable=True)
        for identity, expected in [((7, 91), True), ((7, 92), False), ((), False)]:
            with self.subTest(identity=identity):
                exe, ctrl, *_ = self._make_executor([field], {(453, 427): [field]})
                exe.ui_inspector._focused_provider = lambda _: dict(field, x=466, runtime_id=identity)
                res = exe.execute("type_into_id", {"id": 1, "text": "sample", "press_enter": True})
                self.assertEqual(res["ok"], expected, res)
                self.assertEqual(ctrl.type_text.called, expected)
                self.assertEqual(ctrl.press_key.called, expected)

    def test_shortcut_waits_for_new_field_before_typing(self):
        old = dict(name="Search", control_type="Edit", x=300, y=400, editable=True, is_password=False)
        bar = dict(old, name="Address", x=500, y=70, runtime_id=(1, 35))
        exe, ctrl, *_ = self._make_executor([old])
        ctrl.hotkey.return_value = ["ctrl", "l"]
        reads = iter([old, bar, bar])
        exe.ui_inspector._focused_provider = lambda _: next(reads, bar)
        self.assertTrue(exe.execute("hotkey", {"keys": ["ctrl", "l"]})["ok"])
        self.assertTrue(exe.execute("type_text", {"text": "sample"})["ok"])
        exe.ui_inspector._focused_provider = lambda _: dict(bar, runtime_id=(1, 36))
        self.assertFalse(exe.execute("type_text", {"text": "more"})["ok"])
        ctrl.type_text.assert_called_once()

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

        executor.ui_inspector._focused_provider = lambda _: dict(elements[0], editable=True, is_password=False)
        res = executor.execute("type_into_id", {"id": 1, "text": "arijit", "clear_first": True, "press_enter": True})
        self.assertTrue(res["ok"], res)
        ctrl.hotkey.assert_called_once_with(["ctrl", "a"])
        self.assertEqual([c.args for c in ctrl.press_key.call_args_list], [("backspace",), ("enter",)])
        ctrl.type_text.assert_called_once_with("arijit", before_input=executor._check_input)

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

    def test_press_key_supports_slash_shortcut(self):
        from backend.os_control.windows_input import VK_MAP

        self.assertEqual(VK_MAP["/"], 0xBF)
        self.assertEqual(VK_MAP["slash"], 0xBF)

    def test_click_id_probes_unobstructed_bbox_offset_when_center_occluded_by_hud(self):
        elements = [
            {"name": "Lofi Music Mix", "control_type": "Hyperlink", "x": 550, "y": 500, "width": 300, "height": 40},
        ]
        # Center (550, 500) is covered by FLUX HUD, but left interior offset (448, 500) is unobstructed!
        point_map = {
            (550, 500): [{"name": "FLUX chat log", "control_type": "Group", "help": "", "automation_id": ""}],
            (448, 500): [{"name": "Lofi Music Mix", "control_type": "Hyperlink", "help": "", "automation_id": ""}],
        }
        executor, ctrl, _points, _snap = self._make_executor(elements, point_map=point_map)
        res = executor.execute("click_id", {"id": 1})
        self.assertTrue(res["ok"], res)
        self.assertIn("unobstructed offset", res["detail"])
        ctrl.click.assert_called_once_with(448.0, 500.0, button="left", clicks=1, before_press=ANY)

    def test_click_id_falls_back_to_rescan_when_hit_test_returns_chrome_document(self):
        elements = [
            {"name": "Search", "control_type": "ComboBox", "x": 460, "y": 133, "width": 280, "height": 34},
        ]
        point_map = {
            (460, 133): [{"name": "(1448) musicmusic - YouTube", "control_type": "Document", "help": "", "automation_id": ""}],
        }
        executor, ctrl, _points, _snap = self._make_executor(elements, point_map=point_map)
        ctrl.get_active_window.return_value = {"title": "(1448) musicmusic - YouTube - Google Chrome", "hwnd": 77}

        res = executor.execute("click_id", {"id": 1})
        self.assertTrue(res["ok"], res)
        self.assertIn("verified by rescan", res["detail"])
        ctrl.click.assert_called_once_with(460.0, 133.0, button="left", clicks=1, before_press=ANY)

    def test_goal_aware_select_elements_preserves_target_song_under_cap(self):
        from backend.os_control.grounding import focus_terms_from_goal

        raw = [
            {"name": f"Sidebar Item {i}", "control_type": "Button", "x": 60, "y": 100 + i * 15, "width": 80, "height": 20}
            for i in range(40)
        ]
        # Target song is a Hyperlink (lower base priority than Button) that would otherwise be dropped by max_elements=10.
        raw.append({
            "name": "Kesariya - Brahmāstra | Arijit Singh (Official Video)",
            "control_type": "Hyperlink",
            "x": 520,
            "y": 420,
            "width": 320,
            "height": 34,
        })
        terms = focus_terms_from_goal("bhai Kesariya Arijit Singh song play karo")
        self.assertIn("kesariya", terms)
        self.assertIn("arijit", terms)
        selected = select_elements(raw, max_elements=10, focus_terms=terms)
        self.assertTrue(any("Kesariya" in el["name"] for el in selected))

    def test_uia_rect_clipping_targets_visible_portion_and_drops_hidden(self):
        from backend.os_control.ui_automation import _rect_to_norm_box

        # Viewport starts at y=120 (below browser chrome) to y=1040 on a 1920x1080 screen.
        viewport = (0, 120, 1920, 1040)
        # Card half-scrolled under browser toolbar: pixel y=[60..180] -> visible portion is [120..180], center y=150.
        box = _rect_to_norm_box((200, 60, 600, 180), 1920, 1080, clip=viewport)
        self.assertIsNotNone(box)
        nx, ny, _nw, _nh = box
        # Center must be inside the visible viewport (y >= 120px => ny >= 111), not at raw center 120px.
        self.assertGreater(ny, 130)
        self.assertAlmostEqual(nx, int(round(400 / 1919 * 1000)), delta=1)

        # Almost completely scrolled above viewport (only 2px peeking below toolbar) -> dropped.
        self.assertIsNone(_rect_to_norm_box((200, 20, 600, 122), 1920, 1080, clip=viewport))

    def test_click_id_supports_rich_label_match_and_ocr_cdp_sources(self):
        # 1) Rich YouTube Hyperlink matching inner hit-tested child Text node
        elements = [
            {"name": "Kesariya - Brahmāstra | Ranbir Kapoor", "control_type": "Hyperlink", "x": 520, "y": 420, "width": 320, "height": 34},
        ]
        point_map = {
            (520, 420): [{"name": "Kesariya - Brahmāstra", "control_type": "Text", "help": "", "automation_id": ""}],
        }
        executor, ctrl, _points, _snap = self._make_executor(elements, point_map=point_map)
        res = executor.execute("click_id", {"id": 1})
        self.assertTrue(res["ok"], res)
        self.assertIn("verified by hit-test", res["detail"])

        # 2) OCR-grounded element inside a custom container pane succeeds on a clean snapshot
        from backend.os_control.grounding import GroundedElement, GroundingSnapshot

        ocr_snap = GroundingSnapshot(
            elements=(
                GroundedElement(id=1, name="Play Kesariya", control_type="Text", x=500, y=500, width=120, height=28, source="ocr"),
            ),
            hwnd=77,
            window_title="Spotify",
        )
        point_map[(500, 500)] = [{"name": "Spotify Canvas", "control_type": "Pane", "help": "", "automation_id": ""}]
        ctrl.get_active_window.return_value = {"title": "Spotify", "hwnd": 77}
        executor.set_grounding(ocr_snap)
        ocr_res = executor.execute("click_id", {"id": 1})
        self.assertTrue(ocr_res["ok"], ocr_res)
        self.assertIn("grounded via ocr", ocr_res["detail"])

        # Subsequent click_id on now-dirty snapshot must be blocked
        dirty_res = executor.execute("click_id", {"id": 1})
        self.assertFalse(dirty_res["ok"])

    def test_scroll_visual_verification_and_scroll_until_visible(self):
        safety = SafetyGuard(mouse_takeover_enabled=False)
        safety.sleep_interruptible = lambda _s: None
        ctrl = MagicMock(spec=WindowsController)
        ctrl.safety = safety
        ctrl.get_active_window.return_value = {"title": "YouTube - Google Chrome", "hwnd": 77}
        ctrl.click.return_value = (960, 540)

        frame_state = {"val": 20, "scrolls": 0, "move_screen": True}

        def fake_scroll(amount, nx=None, ny=None, *, after_first=None):
            frame_state["scrolls"] += 1
            if frame_state["move_screen"]:
                frame_state["val"] = (frame_state["val"] + 60) % 240
            return amount

        ctrl.scroll.side_effect = fake_scroll
        # Move real texture rather than changing the brightness of a blank page.
        texture = Image.effect_noise((480, 560), 60).convert("RGB")
        def grab():
            y = frame_state["val"]
            return texture.crop((0, y, 480, y + 270))
        screen = ScreenCapture(max_edge=640, grabber=grab)

        # Target appears on the 2nd scroll
        def dynamic_elements(_t):
            if frame_state["scrolls"] >= 2:
                return [{"name": "Kesariya Official Video", "control_type": "Hyperlink", "x": 520, "y": 460, "width": 260, "height": 34}]
            return [{"name": "Sponsored Ad", "control_type": "Hyperlink", "x": 520, "y": 300, "width": 260, "height": 34}]

        inspector = UIAutomationInspector(element_provider=dynamic_elements)
        executor = OSExecutor(controller=ctrl, safety=safety, ui_inspector=inspector, screen=screen)

        # 1) Plain scroll verifies movement
        s_ok = executor.execute("scroll", {"target_window": "YouTube", "x": 500, "y": 500, "amount": -5})
        self.assertTrue(s_ok["ok"], s_ok)
        self.assertTrue(s_ok["effect_verified"])
        self.assertIn("content moved", s_ok["detail"])

        # 2) scroll_until_visible finds and clicks target once it scrolls into view
        frame_state["scrolls"] = 0
        suv = executor.execute(
            "scroll_until_visible",
            {"query": "Kesariya Official Video", "target_window": "YouTube", "x": 500, "y": 500, "click": True},
        )
        self.assertTrue(suv["ok"], suv)
        self.assertTrue(suv["found"])
        self.assertTrue(suv["clicked"])
        self.assertEqual(suv["scrolls"], 2)
        ctrl.click.assert_called_once_with(520, 460, button="left", clicks=1, before_press=ANY)

        # 3) Boundary detection: stops after 1 unchanged scroll instead of looping max_scrolls
        frame_state["scrolls"] = 0
        frame_state["move_screen"] = False
        boundary = executor.execute(
            "scroll_until_visible",
            {"query": "Nonexistent Track", "target_window": "YouTube", "x": 500, "y": 500, "max_scrolls": 6},
        )
        self.assertFalse(boundary["ok"])
        self.assertEqual(boundary["scrolls"], 1)
        self.assertIn("end of the scrollable content", boundary["error"])


if __name__ == "__main__":
    unittest.main()
