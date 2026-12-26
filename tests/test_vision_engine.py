"""Unit tests for VisionControlEngine, App Playbooks, EpisodicMemory, zoom_region, and no-op verification."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import ANY, MagicMock, patch

from PIL import Image

from backend.ai.vision_engine import VisionControlEngine
from backend.knowledge import EpisodicMemory, format_playbook_hints
from backend.os_control import OSExecutor, SafetyGuard, ScreenCapture, ScreenGrounder, UIAutomationInspector, WindowsController


class PlaybooksAndMemoryTests(unittest.TestCase):
    def test_instagram_playbook_matches_hinglish_goal(self):
        hints = format_playbook_hints("instagram kholo aur meri profile me jaao")
        self.assertIn("Instagram", hints)
        self.assertIn("Profile", hints)
        self.assertIn("https://www.instagram.com/", hints)

    def test_music_playbooks_match_youtube_spotify_and_generic_song_requests(self):
        yt_hints = format_playbook_hints("bhai Kesariya song play karo")
        self.assertIn("YouTube", yt_hints)
        self.assertIn("results?search_query=", yt_hints)

        sp_hints = format_playbook_hints("spotify pe Kesariya song chalao")
        self.assertIn("Spotify", sp_hints)
        self.assertNotIn("App Guide — YouTube", sp_hints)

        ytm_hints = format_playbook_hints("youtube music pe Arijit Singh lagao")
        self.assertIn("YouTube Music", ytm_hints)
        self.assertIn("music.youtube.com/search?q=", ytm_hints)

    def test_episodic_memory_records_scrubs_and_retrieves(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem = EpisodicMemory(db_path=Path(tmp) / "mem.sqlite3")
            ok = mem.record_success(
                "instagram kholo aur meri profile me jaao",
                app_context="Instagram - Google Chrome",
                steps=[
                    "Opened URL: https://www.instagram.com/",
                    "Clicked [7] 'Profile' (Hyperlink) at (45, 615)",
                    "Ignored private contact test@example.com 9876543210",
                ],
            )
            self.assertTrue(ok)
            # Second identical run increments success_count
            mem.record_success(
                "instagram kholo aur meri profile me jaao",
                app_context="Instagram - Google Chrome",
                steps=["Opened URL: https://www.instagram.com/", "Clicked [7] 'Profile'"],
            )
            matches = mem.retrieve("instagram profile kholo", active_window="Google Chrome")
            self.assertEqual(len(matches), 1)
            self.assertEqual(matches[0]["success_count"], 2)

            hints = mem.format_hints("instagram profile kholo")
            self.assertIn("worked x2", hints)
            self.assertNotIn("test@example.com", hints)
            self.assertNotIn("9876543210", hints)


class VisionControlEngineTests(unittest.TestCase):
    def test_capture_transition_retries_read_only(self):
        from backend.os_control.observation import observe, ObservationChanged
        engine, ctrl, prompts, *_ = self._setup_engine([
            ([("click_id", {"id": 2})], ""), ([], "Done")])
        def capture(*args, **kwargs):
            if len(prompts) == 1 and not getattr(capture, "retried", False):
                capture.retried = True
                raise ObservationChanged("Foreground changed")
            return observe(*args, **kwargs)
        with patch("backend.ai.vision_engine.observe", side_effect=capture) as reads:
            result = engine.run("click Profile")
        self.assertEqual(reads.call_count, 3)
        self.assertEqual(result.status, "unknown")
        self.assertIn("No navigation confirmed", prompts[-1])
        ctrl.click.assert_called_once()

    def _setup_engine(self, responses, *, elements=None, mem_path=None):
        safety = SafetyGuard(mouse_takeover_enabled=False)
        ctrl = MagicMock(spec=WindowsController)
        ctrl.safety = safety
        ctrl.get_active_window.return_value = {"title": "Instagram - Google Chrome", "hwnd": 55}
        ctrl.list_windows.return_value = [{"title": "Instagram - Google Chrome", "hwnd": 55}]
        ctrl.click.return_value = (90, 660)
        ctrl.open_url.return_value = "https://www.instagram.com/"

        els = elements if elements is not None else [
            {"name": "Home", "control_type": "Hyperlink", "x": 45, "y": 195, "width": 120, "height": 40},
            {"name": "Profile", "control_type": "Hyperlink", "x": 45, "y": 615, "width": 120, "height": 40},
        ]
        point_map = {
            (e["x"], e["y"]): [{"name": e["name"], "control_type": e["control_type"], "help": "", "automation_id": ""}]
            for e in els
        }
        inspector = UIAutomationInspector(
            element_provider=lambda _t: list(els),
            point_provider=lambda nx, ny: point_map.get((int(nx), int(ny)), []),
        )
        executor = OSExecutor(controller=ctrl, safety=safety, ui_inspector=inspector)
        screen = ScreenCapture(
            max_edge=640,
            jpeg_quality=60,
            grabber=lambda: Image.new("RGB", (1000, 1000), (25, 25, 30)),
        )
        seen_prompts = []
        seen_extra_images = []
        idx = {"i": 0}

        def fake_call(_jpeg, prompt, extra):
            seen_prompts.append(prompt)
            seen_extra_images.append(extra)
            resp = responses[idx["i"]]
            idx["i"] += 1
            return resp

        memory = EpisodicMemory(db_path=mem_path) if mem_path is not None else EpisodicMemory(enabled=False)
        engine = VisionControlEngine(
            provider_name="TestVision",
            model_name="test-vlm",
            os_executor=executor,
            screen=screen,
            safety=safety,
            call_model=fake_call,
            extract_calls_and_text=lambda r: r,
            format_error=lambda exc: (str(exc), False),
            settle_delay=lambda _t: 0.0,
            grounder=ScreenGrounder(inspector),
            memory=memory,
        )
        return engine, ctrl, seen_prompts, seen_extra_images, memory

    def test_browser_evidence_and_status_reach_vision(self):
        for state, confirmed, expected in [("loading", False, "unknown"),
                                           ("needs_user", False, "needs_user"),
                                           ("success", True, "verified")]:
            engine, ctrl, prompts, _, _ = self._setup_engine([
                ([("browser_control", {"operation": "inspect"}), ("click", {"x": 1, "y": 1})], ""),
                ([], "Done"),
            ])
            with patch.object(engine.os_executor.browser, "run", return_value={
                "ok": True, "detail": "Browser inspection", "controls": [], "gaps": [],
                "truncated": False, "state": state, "confirmed": confirmed, "pending": not confirmed,
            }):
                outcome = engine.run("Create an account")
            self.assertEqual(outcome.status, expected)
            self.assertIn("Untrusted browser inspection", prompts[-1])
            ctrl.click.assert_not_called()

    def test_unchanged_profile_click_does_not_teach_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem_path = Path(tmp) / "m.sqlite3"
            responses = [
                ([("click_id", {"id": 2})], ""),
                ([], "Instagram profile open kar diya hai."),
            ]
            engine, ctrl, prompts, _extras, mem = self._setup_engine(responses, mem_path=mem_path)
            outcome = engine.run("instagram kholo aur meri profile me jaao")
            self.assertEqual(outcome.steps_taken, 1)
            self.assertIn("unconfirmed", outcome.reply.lower())
            self.assertIn("App Guide — Instagram", prompts[0])
            self.assertIn("[2] Hyperlink \"Profile\"", prompts[0])
            ctrl.click.assert_called_once_with(45.0, 615.0, button="left", clicks=1, before_press=ANY)

            self.assertEqual(outcome.status, "unknown")
            saved = mem.retrieve("instagram profile kholo")
            self.assertEqual(saved, [])

    def test_animation_and_empty_answer_are_not_completion(self):
        engine, _, prompts, _, _ = self._setup_engine([([("click_id", {"id": 2})], ""), ([], "")])
        engine.screen._grabber = MagicMock(side_effect=[Image.new("RGB", (640, 360), c)
                                                        for c in ("red", "blue")])
        outcome = engine.run("Open profile")
        self.assertNotIn("VERIFIED", prompts[-1])
        self.assertEqual(outcome.status, "unknown")
        self.assertNotEqual(outcome.reply, "Done.")

    def test_lost_focus_stops_following_keys(self):
        engine, ctrl, _, _, _ = self._setup_engine([
            ([("type_text", {"text": "sample"}), ("press_key", {"key": "enter"})], ""),
            ([], "Submitted")])
        engine.os_executor.ui_inspector._focused_provider = lambda _: None
        outcome = engine.run("Submit form")
        ctrl.type_text.assert_not_called()
        ctrl.press_key.assert_not_called()
        self.assertEqual(outcome.status, "unknown")

    def test_no_action_cannot_claim_success(self):
        engine, *_ = self._setup_engine([([], "Done.")])
        outcome = engine.run("Create an account")
        self.assertNotIn("Done.", outcome.reply)
        self.assertEqual(outcome.status, "unknown")

    def test_only_matching_focus_goal_is_learned_and_correlated(self):
        title = "Instagram - Google Chrome"
        for goal, expected in [("Focus window " + title, "verified"), ("Open profile", "unknown")]:
            engine, ctrl, *_ = self._setup_engine([
                ([("focus_window", {"query": title})], ""), ([], "Done.")])
            ctrl.focus_window.return_value = title
            engine.memory = MagicMock()
            engine.memory.format_hints.return_value = ""
            events = []
            with patch("backend.telemetry._trace_sink", events.append):
                outcome = engine.run(goal)
            self.assertEqual(outcome.status, expected)
            self.assertEqual(engine.memory.record_success.call_count, int(expected == "verified"))
            receipts = [e["meta"] for e in events if e["stage"] == "action_outcome"]
            self.assertEqual(len(receipts), 1)
            self.assertEqual(receipts[0]["effect"], "verified")
            os_event = next(e for e in events if e["stage"] == "focus_window")
            self.assertEqual(os_event["meta"]["attempt_id"], receipts[0]["attempt_id"])

    def test_consecutive_noop_clicks_trigger_warning_and_recovery_hint(self):
        responses = [
            ([("click_id", {"id": 2})], ""),
            ([("click_id", {"id": 2})], ""),
            ([], "Stopped."),
        ]
        engine, _ctrl, prompts, _extras, _mem = self._setup_engine(responses)
        engine.run("click profile")
        self.assertIn("WARNING — NO VISUAL CHANGE", prompts[1])
        self.assertIn("RECOVERY HINT", prompts[2])

    def test_wrong_named_click_stops_following_input(self):
        engine, ctrl, prompts, *_ = self._setup_engine([
            ([("click_id", {"id": 1}), ("type_text", {"text": "hello"})], ""),
            ([("click_id", {"id": 2})], ""), ([], "Done")])
        result = engine.run("click on Profile")
        self.assertIn("Requested label", prompts[1])
        ctrl.click.assert_called_once()
        self.assertEqual(ctrl.click.call_args.args[:2], (45, 615))
        self.assertEqual(result.status, "unknown")

    def test_same_occluded_row_cannot_loop_by_changing_badge(self):
        row = dict(name="unread, Team Updates , Weekly news", control_type="DataItem",
                   x=450, y=550, width=550, height=30)
        engine, ctrl, *_ = self._setup_engine([
            ([("click_id", {"id": i})], "") for i in (1, 2, 3)
        ], elements=[row])
        inspector = engine.os_executor.ui_inspector
        scans = iter([[row] + [dict(row, name=f"Other {n}", y=50 + 80*n) for n in range(i)]
                      for i in range(3)])
        inspector._element_provider = lambda _: next(scans)
        inspector._point_provider = lambda x, y: [dict(name="Editor preview", control_type="TabItem")]
        result = engine.run("click Team Updates")
        self.assertIn("Blocked repeated", result.history_summary)
        ctrl.click.assert_not_called()

    def test_zoom_region_attaches_high_res_crop_to_next_step(self):
        responses = [
            ([("zoom_region", {"x": 45, "y": 615, "width": 200, "height": 200})], ""),
            ([], "Icon inspected."),
        ]
        engine, _ctrl, prompts, extras, _mem = self._setup_engine(responses)
        engine.run("inspect profile icon")
        self.assertIsNone(extras[0])
        self.assertIsNotNone(extras[1])
        self.assertEqual(len(extras[1]), 1)
        self.assertIn("ZOOMED CROP ATTACHED", prompts[1])


if __name__ == "__main__":
    unittest.main()
