"""Unit tests for Phase 4 GeminiLiveSession and Runtime Live Mode / guidance / Whisper config IPC."""

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import ANY, MagicMock, patch

from google.genai import types
import numpy as np
from PIL import Image

from backend import config
from backend.ai import GeminiLiveSession
from backend.ai.live_session import _resample_pcm16, _level_live_audio
from backend.os_control import (
    GROUNDED_TOOL_DECLARATIONS,
    OSExecutor,
    SafetyGuard,
    ScreenCapture,
    TOOL_DECLARATIONS,
    UIAutomationInspector,
)
from backend.os_control.windows_input import WindowsController


class FakeLiveAsyncSession:
    """Mock of google.genai.live.AsyncSession for deterministic GeminiLiveSession tests."""

    def __init__(self, turns=None):
        """
        turns: list of turns; each turn is a list of response objects (or async callables
        returning a response / None) yielded by one call to session.receive().
        If None, receive() waits until close_receive() is called.
        """
        self._turns = list(turns) if turns is not None else []
        self._turn_idx = 0
        self.realtime_inputs = []
        self.tool_responses = []
        self.closed = False
        self._hold_event = None
        self._hold_open = turns is None

    def hold_open(self):
        self._hold_open = True

    def release(self):
        self._hold_open = False
        if self._hold_event is not None:
            self._hold_event.set()

    async def send_realtime_input(self, **kwargs):
        self.realtime_inputs.append(kwargs)

    async def send_tool_response(self, function_responses):
        self.tool_responses.extend(function_responses)

    async def receive(self):
        if self._turn_idx < len(self._turns):
            turn = self._turns[self._turn_idx]
            self._turn_idx += 1
            for item in turn:
                if callable(item):
                    res = item()
                    if asyncio.iscoroutine(res):
                        res = await res
                    if res is not None:
                        yield res
                else:
                    yield item
            return

        if self._hold_open:
            if self._hold_event is None:
                self._hold_event = asyncio.Event()
            await self._hold_event.wait()


class FakeLiveClient:
    """Mock of google.genai.Client exposing client.aio.live.connect(model=..., config=...)."""

    def __init__(self, fake_session: FakeLiveAsyncSession):
        self.fake_session = fake_session
        self.connect_calls = []
        outer = self

        class _ConnectCtx:
            def __init__(self, model, cfg):
                outer.connect_calls.append({"model": model, "config": cfg})

            async def __aenter__(self):
                return outer.fake_session

            async def __aexit__(self, exc_type, exc, tb):
                outer.fake_session.closed = True
                return False

        class _LiveNamespace:
            def connect(self, *, model, config):
                return _ConnectCtx(model, config)

        class _AioNamespace:
            live = _LiveNamespace()

        self.aio = _AioNamespace()


def _make_mock_executor(ui_elements=None, focused_element=None):
    guard = SafetyGuard(mouse_takeover_enabled=False)
    ctrl = MagicMock(spec=WindowsController)
    ctrl.safety = guard
    ctrl.click.return_value = (960, 540)
    ctrl.get_active_window.return_value = {"title": "Settings", "hwnd": 1}
    highlights = []
    clears = []
    default_elements = ui_elements if ui_elements is not None else [
        {"name": "Search YouTube", "control_type": "Edit", "x": 460, "y": 55, "width": 320, "height": 34},
        {"name": "Play", "control_type": "Button", "x": 120, "y": 640, "width": 36, "height": 36},
    ]
    inspector = UIAutomationInspector(
        element_provider=lambda _t: list(default_elements),
        focused_provider=lambda _t: focused_element,
    )
    executor = OSExecutor(
        controller=ctrl,
        safety=guard,
        on_highlight=lambda payload: highlights.append(payload),
        on_clear_highlights=lambda: clears.append(True),
        ui_inspector=inspector,
    )
    return executor, ctrl, guard, highlights, clears


def _make_screen(colors):
    frames = [Image.new("RGB", (640, 360), color) for color in colors]
    idx = {"i": 0}

    def grabber():
        pos = min(idx["i"], len(frames) - 1)
        idx["i"] += 1
        return frames[pos]

    return ScreenCapture(max_edge=512, jpeg_quality=65, diff_threshold=2.2, grabber=grabber)


def _server_content_msg(
    *,
    audio_chunks=None,
    input_text=None,
    output_text=None,
    interrupted=False,
    turn_complete=False,
    generation_complete=False,
):
    parts = None
    if audio_chunks:
        parts = [SimpleNamespace(inline_data=SimpleNamespace(data=chunk)) for chunk in audio_chunks]
    content = SimpleNamespace(
        interrupted=True if interrupted else None,
        input_transcription=SimpleNamespace(text=input_text) if input_text is not None else None,
        output_transcription=SimpleNamespace(text=output_text) if output_text is not None else None,
        model_turn=SimpleNamespace(parts=parts) if parts is not None else None,
        turn_complete=turn_complete,
        generation_complete=generation_complete,
    )
    return SimpleNamespace(server_content=content, tool_call=None, tool_call_cancellation=None)


class LiveClickTests(unittest.IsolatedAsyncioTestCase):
    async def test_short_link_name_and_spoken_confusion(self):
        self.elements[:] = [dict(self.elements[0], name="Alpine Wave Mini", control_type="Hyperlink")]
        badge = (await self.publish()).elements[0].id
        self.live._output_transcript_buf.append("I see Alpine Wave Mini.")
        self.live._flush_output_transcript()
        self.live._begin_request("Wade वाले पे क्लिक करो।")
        for tool, args in [("click_id", {"id": badge}), ("click", {"x": 400, "y": 210})]:
            blocked = await self.call(tool, **args)
            self.assertTrue(blocked["retry_blocked"])
            self.assertEqual(blocked["status"], "needs_user")
            self.assertIn("Alpine Wave Mini", blocked["suggested_links"][0])
        self.ctrl.click.assert_not_called()
        self.live._begin_request("Wave वाले पे क्लिक करो।")
        result = await self.call("click_id", id=badge)
        self.assertTrue(result["ok"], result)
        self.assertIn("No navigation confirmed", result["next_step"])
        self.ctrl.click.assert_called_once()

    async def test_checkbox_moves_during_scroll_then_changes_state(self):
        box = dict(self.elements[0], name="Include charts", control_type="CheckBox",
                   runtime_id=(1, 2), state="off")
        self.elements[:] = [box]
        badge = (await self.publish()).elements[0].id
        box["y"] += 100
        self.assertEqual((await self.publish()).elements[0].id, badge)
        def toggle(*args, **kwargs):
            box["state"] = "on"
            return 400, 310
        self.ctrl.click.side_effect = toggle
        response = await self.call("click_id", id=badge)
        self.assertEqual(response["observed_state"], "on")
        self.assertTrue(response["effect_verified"])
        current = self.live.os_executor.grounding.elements[0].id
        self.assertNotEqual(badge, current)
        self.assertTrue((await self.call("click_id", id=current))["retry_blocked"])
        self.ctrl.click.assert_called_once()

    async def test_checkbox_unknown_stops_dependent_batch_even_if_click_delivered(self):
        self.elements.append(dict(name="Include charts", control_type="CheckBox",
                                  x=400, y=420, width=30, height=30))
        snap = await self.publish()
        calls = [SimpleNamespace(name="click_id", args={"id": el.id}, id=str(el.id))
                 for el in reversed(snap.elements)]
        await self.live._execute_tool_calls_locked(self.session, calls)
        response = self.session.tool_responses[-2].response
        self.assertEqual(response["effect_reason"], "state_unconfirmed")
        self.assertIn("unconfirmed", response["next_step"])
        self.assertFalse(self.session.tool_responses[-1].response["ok"])
        self.ctrl.click.assert_called_once()

    async def asyncSetUp(self):
        self.elements = [dict(name="Open library", control_type="Button", x=400, y=210, width=110, height=36)]
        executor, self.ctrl, safety, *_ = _make_mock_executor(self.elements)
        executor.ui_inspector._point_provider = lambda x, y: [
            el for el in self.elements if (x, y) == (el["x"], el["y"])
        ]
        self.original = executor
        self.image = Image.new("RGB", (640, 360))
        self.image.putpixel((320, 180), (255, 255, 255))
        self.live = GeminiLiveSession(os_executor=executor, safety=safety,
                                      screen=ScreenCapture(grabber=lambda: self.image))
        self.live._post_action_settle_delay = lambda _: 0
        self.session = FakeLiveAsyncSession()
        await self.publish()

    async def publish(self):
        frame, snap = await self.live._capture_screen_frame()
        await self.live._publish_frame(self.session, frame, snap)
        return snap

    async def call(self, name, **args):
        call = SimpleNamespace(name=name, args=args, id="test")
        await self.live._execute_tool_calls_locked(self.session, [call])
        return self.session.tool_responses[-1].response

    async def test_only_published_frames_update_the_reference_and_ids(self):
        exe = self.live.os_executor
        self.assertIsNone(self.original.grounding)
        self.assertIs(exe._screen, self.live.screen)
        original = exe.grounding.elements[0].id
        self.assertEqual((await self.publish()).elements[0].id, original)
        self.elements[0]["name"] = "Replace file"
        self.image.putpixel((320, 180), (0, 0, 0))
        frame, snap = await self.live._capture_screen_frame()
        self.assertEqual(exe.grounding.elements[0].id, original)
        self.assertFalse(exe._screen.unchanged_detail(500, 500))
        await self.live._publish_frame(self.session, frame, snap)
        self.assertNotEqual(exe.grounding.elements[0].id, original)
        result = await self.call("click_id", id=original)
        self.assertFalse(result["ok"])
        self.ctrl.click.assert_not_called()

    async def test_moved_window_and_changed_document_invalidate_badges(self):
        for key, value in [("bounds", (10, 0, 610, 360)), ("document_id", "new")]:
            active = dict(hwnd=1, title="Settings", bounds=(0, 0, 600, 360), document_id="old")
            self.ctrl.get_active_window.return_value = active
            snap = await self.publish()
            active[key] = value
            result = await self.call("click_id", id=snap.elements[0].id)
            self.assertFalse(result["ok"])
        self.ctrl.click.assert_not_called()

    async def test_same_label_replacement_before_move_is_rejected(self):
        self.elements[0]["automation_id"] = "old"
        snap = await self.publish()
        self.elements[0]["automation_id"] = "replacement"
        self.assertFalse((await self.call("click_id", id=snap.elements[0].id))["ok"])
        self.ctrl.click.assert_not_called()

    async def test_live_animation_and_unchanged_form_both_lack_proof(self):
        self.ctrl.click.side_effect = [(400, 210), (400, 210)]
        for changed, shade in [(True, "white"), (False, "white")]:
            self.image.paste(shade, (0, 0, 640, 360))
            result = await self.call("click_id", id=self.live.os_executor.grounding.elements[0].id)
            self.assertTrue(result["ok"])
            self.assertEqual(result["effect"], "unknown")
            self.assertFalse(result["effect_verified"])
            self.assertEqual(result["screen_changed"], changed)

    async def test_browser_status_survives_live_response(self):
        self.assertIs(self.original.browser, self.live.os_executor.browser)
        with patch.object(self.original.browser, "run", return_value={
            "ok": True, "state": "loading", "pending": True, "detail": "Browser loading",
        }):
            response = await self.call("browser_control", operation="inspect")
        self.assertTrue(response["pending"])
        self.assertEqual(response["goal_status"], "unknown")

    async def test_live_click_correlates_focus_proof_without_recording_input(self):
        field = dict(name="Email", control_type="Edit", x=500, y=400, width=120, height=30,
                     is_password=False, editable=True)
        self.elements[:] = [field]
        self.live.os_executor.ui_inspector._focused_provider = lambda _: field
        self.ctrl.type_text.return_value = 6
        snap = await self.publish()
        events = []
        with patch("backend.telemetry._trace_sink", events.append):
            result = await self.call("click_id", id=snap.elements[0].id)
            typed = await self.call("type_text", text="marker-private")
        self.assertTrue(typed["ok"], typed)
        self.assertTrue(result["effect_verified"])
        self.assertEqual(result["goal_status"], "unknown")
        self.assertNotIn("marker-private", str(events))
        linked = [e for e in events if e["meta"].get("attempt_id") == result["attempt_id"]]
        self.assertEqual([e["stage"] for e in linked].count("action_outcome"), 1)
        self.assertIn("tool_result", [e["stage"] for e in linked])

    async def test_failure_refreshes_before_response_and_blocks_nearby_guess(self):
        events = []
        send = self.session.send_tool_response
        async def record(function_responses):
            events.append(len(self.session.realtime_inputs))
            await send(function_responses)
        self.session.send_tool_response = record
        self.ctrl.click.side_effect = RuntimeError("blocked")
        result = await self.call("click", x=700, y=300)
        self.assertFalse(result["ok"])
        self.assertIn("Open library", result["visible_controls"])
        self.assertEqual(events, [2])
        repeated = await self.call("click", x=703, y=302)
        self.assertTrue(repeated["retry_blocked"])
        self.assertEqual(self.ctrl.click.call_count, 1)
        self.image.paste((255, 255, 255), (410, 88, 480, 145))
        await self.publish()
        self.ctrl.click.side_effect = None
        self.assertTrue((await self.call("click", x=700, y=300))["ok"])

    async def test_delivered_click_surfaces_next_controls_and_blocks_blind_resubmit(self):
        def transition(*args, **kwargs):
            self.elements.append(dict(name="Verify email", control_type="Button",
                                      x=500, y=879, width=120, height=30))
            return (960, 948)

        self.ctrl.click.side_effect = transition
        result = await self.call("click", x=500, y=879)
        self.assertTrue(result["ok"], result)
        self.assertIn("Verify email", result["visible_controls"].splitlines()[0])
        self.assertEqual(len(result["new_control_ids"]), 1)
        repeated = await self.call("click", x=501, y=879)
        self.assertTrue(repeated["retry_blocked"])
        self.assertEqual(self.ctrl.click.call_count, 1)
        self.ctrl.click.side_effect = None
        self.assertTrue((await self.call("click_id", id=result["new_control_ids"][0]))["ok"])

    async def test_delivery_does_not_prove_effect(self):
        result = await self.call("click", x=400, y=210)
        self.assertTrue(result["ok"])
        self.assertEqual(result["delivery"], "delivered")
        self.assertEqual(result["effect"], "unknown")
        self.assertEqual(result["goal_status"], "unknown")

    async def test_focus_failure_stops_live_batch(self):
        calls = [SimpleNamespace(name="type_text", args={"text": "sample"}, id="1"),
                 SimpleNamespace(name="press_key", args={"key": "enter"}, id="2")]
        await self.live._execute_tool_calls_locked(self.session, calls)
        self.ctrl.type_text.assert_not_called()
        self.ctrl.press_key.assert_not_called()
        self.assertFalse(self.session.tool_responses[-1].response["ok"])

    async def test_failed_click_stops_dependent_input_in_batch(self):
        calls = [SimpleNamespace(name="click_id", args={"id": 999}, id="1"),
                 SimpleNamespace(name="type_text", args={"text": "test"}, id="2")]
        await self.live._execute_tool_calls_locked(self.session, calls)
        self.ctrl.type_text.assert_not_called()
        self.assertEqual(len(self.session.tool_responses), 2)
        self.assertFalse(self.session.tool_responses[-1].response["ok"])

    async def test_trace_ids_retry_and_badges(self):
        events = []
        with patch("backend.telemetry._trace_sink", events.append):
            found = await self.call("find_ui_elements", query="Open library")
            self.assertEqual(found["elements"][0]["click_id"], 1)
            self.ctrl.click.side_effect = RuntimeError("blocked")
            await self.call("click_id", id=1)
            self.ctrl.click.side_effect = None
            await self.call("click_id", id=1)
        outcomes = [e for e in events if e["stage"] == "tool_result"]
        failed, recovered = outcomes[-2:]
        self.assertFalse(failed["meta"]["ok"])
        self.assertTrue(recovered["meta"]["ok"])
        self.assertEqual(failed["meta"]["attempt_id"], recovered["meta"]["retry_of"])
        os_error = next(e for e in events if e["category"] == "OS" and e["level"] == "error")
        self.assertEqual(os_error["meta"]["attempt_id"], failed["meta"]["attempt_id"])
        self.assertNotEqual(failed["meta"]["attempt_id"], recovered["meta"]["attempt_id"])
        self.assertIn("duration_ms", recovered["meta"])
        self.assertFalse(any(e["level"] == "warn" and e["stage"] == "post_action_frame" for e in events))

    async def test_search_promotes_deep_control_to_stable_live_badge(self):
        inspector = self.live.os_executor.ui_inspector
        def scan(timeout):
            inspector.scan_truncated = timeout < 0.7
            return [] if timeout < 0.7 else self.elements
        inspector._element_provider = scan
        self.assertFalse((await self.publish()).elements)
        found = await self.call("find_ui_elements", query="Open library")
        badge = found["elements"][0]["click_id"]
        self.assertEqual((await self.publish()).get(badge).name, "Open library")
        self.assertTrue((await self.call("click_id", id=badge))["ok"])
        self.ctrl.click.assert_called_once()

    async def test_navigation_retries_capture_without_replaying_action(self):
        from backend.os_control.observation import ObservationError
        frame, snap = await self.live._capture_screen_frame()
        self.ctrl.open_url.return_value = "https://example.org"
        with patch.object(self.live, "_capture_screen_frame", side_effect=[
                ObservationError("window changed"), (frame, snap)]):
            result = await self.call("open_url", url="https://example.org")
        self.ctrl.open_url.assert_called_once()
        self.assertIn("Open library", result["visible_controls"])
        self.assertEqual(result["active_window"], "Settings")
        self.assertFalse(result["effect_verified"])

    async def test_spoken_target_blocks_wrong_badge_then_accepts_matching_row(self):
        self.elements[:] = [
            dict(self.elements[0], name="Compose"),
            dict(self.elements[0], name="unread, Superset , New update", control_type="DataItem", y=320),
        ]
        snap = await self.publish()
        self.live._input_transcript_buf.extend(["Super Set वाले ", "पे क्लिक करो।"])
        self.live._flush_input_transcript()
        wrong = await self.call("click_id", id=snap.elements[0].id)
        self.assertEqual(wrong["target_status"], "intent_mismatch")
        self.assertIn("Super Set", wrong["recovery"])
        self.assertFalse((await self.call("click", x=400, y=210))["ok"])
        self.ctrl.click.assert_not_called()
        found = await self.call("find_ui_elements", query="Super Set")
        self.assertEqual(found["count"], 1)
        correct = await self.call("click_id", id=found["elements"][0]["click_id"])
        self.assertTrue(correct["ok"], correct)
        self.assertEqual(correct["goal_status"], "unknown")
        self.ctrl.click.assert_called_once()

    async def test_repeated_blocked_control_requires_new_request(self):
        self.ctrl.click.side_effect = RuntimeError("covered")
        for _ in range(2):
            self.assertFalse((await self.call("click_id", id=1))["ok"])
        self.assertTrue((await self.call("click_id", id=1))["retry_blocked"])
        self.assertEqual(self.ctrl.click.call_count, 2)
        self.live._begin_request("Click Open library")
        self.ctrl.click.side_effect = None
        self.assertTrue((await self.call("click_id", id=1))["ok"])

    async def test_superseded_batch_never_clicks(self):
        old_turn = self.live._user_turn
        self.live._begin_request("stop")
        call = SimpleNamespace(name="click_id", args={"id": 1}, id="old")
        await self.live._execute_tool_calls_locked(self.session, [call], old_turn)
        self.ctrl.click.assert_not_called()

    def test_live_audio_levels_preserve_silence_and_avoid_clipping(self):
        quiet = np.tile([100, -100], 800).astype("<i2")
        boosted = np.frombuffer(_level_live_audio(quiet.tobytes()), dtype="<i2")
        self.assertGreater(boosted.max(), quiet.max())
        for level in (0, 15, 31000):
            raw = np.full(1600, level, dtype="<i2").tobytes()
            self.assertEqual(_level_live_audio(raw), raw)

    async def test_input_badge_survives_resize_but_not_replacement(self):
        self.elements[0].update(control_type="Edit", name="Search", runtime_id=(2, 88))
        badge = (await self.publish()).elements[0].id
        self.elements[0].update(x=430, width=170)
        self.assertEqual((await self.publish()).get(badge).x, 430)
        self.elements[0]["runtime_id"] = (2, 89)
        self.assertIsNone((await self.publish()).get(badge))

    async def test_numbered_action_sends_new_map(self):
        el = self.live.os_executor.grounding.elements[0]
        result = await self.call("click_id", id=el.id)
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(self.session.realtime_inputs), 2)
        self.assertFalse(self.live.os_executor._grounding_dirty)

    async def test_click_element_recovers_from_transient_invalid_observation(self):
        self.live.os_executor.invalidate_observation()
        result = await self.call("click_element", query="Open library")
        self.assertTrue(result["ok"], result)
        self.assertFalse(self.live.os_executor._observation_invalid)


class GeminiLiveSessionTests(unittest.TestCase):
    def test_live_config_protocol_and_non_blocking_tools(self):
        executor, _ctrl, guard, _hl, _clr = _make_mock_executor()
        fake_session = FakeLiveAsyncSession()
        fake_client = FakeLiveClient(fake_session)

        live = GeminiLiveSession(
            os_executor=executor,
            safety=guard,
            api_key="AIza_test",
            model="gemini-3.8-live",
            screen=_make_screen([(10, 10, 10)]),
            client_factory=lambda _k: fake_client,
            audio_enabled=False,
            video_enabled=False,
        )
        self.assertTrue(live.start())
        self.assertTrue(live.wait_until_ready(timeout=3.0))
        live.stop(timeout=3.0)

        self.assertEqual(len(fake_client.connect_calls), 1)
        call = fake_client.connect_calls[0]
        self.assertEqual(call["model"], "gemini-3.8-live")
        cfg = call["config"]
        self.assertIsInstance(cfg, types.LiveConnectConfig)
        self.assertEqual(cfg.response_modalities, [types.Modality.AUDIO])
        self.assertIsNotNone(cfg.input_audio_transcription)
        self.assertIsNotNone(cfg.output_audio_transcription)
        self.assertIsNotNone(cfg.context_window_compression)
        self.assertIsNotNone(cfg.context_window_compression.sliding_window)

        decls = cfg.tools[0].function_declarations
        self.assertEqual(len(decls), len(GROUNDED_TOOL_DECLARATIONS))
        self.assertEqual(len(decls), 26)
        decl_names = {d.name for d in decls}
        self.assertIn("set_slider", decl_names)
        self.assertIn("find_ui_elements", decl_names)
        self.assertIn("maximize_window", decl_names)
        self.assertIn("click_element", decl_names)
        self.assertIn("click_id", decl_names)
        self.assertIn("type_into_id", decl_names)
        self.assertIn("scroll_until_visible", decl_names)
        self.assertIn("setting_control", decl_names)
        self.assertIn("take_screenshot", decl_names)
        for decl in decls:
            self.assertEqual(decl.behavior, types.Behavior.NON_BLOCKING)
        sys_text = cfg.system_instruction.parts[0].text
        self.assertIn("highlight_screen", sys_text)
        self.assertIn("click_element", sys_text)
        self.assertIn("find_ui_elements", sys_text)
        self.assertIn("screen_changed", sys_text)
        self.assertIn("100", sys_text)
        self.assertIn("Hindi", sys_text)
        self.assertIn("Hinglish", sys_text)

    def test_start_without_api_key_emits_error_and_inactive_state(self):
        executor, _ctrl, guard, _hl, _clr = _make_mock_executor()
        errors = []
        states = []
        live = GeminiLiveSession(
            os_executor=executor,
            safety=guard,
            api_key="",
            on_error=errors.append,
            on_state=lambda a, m: states.append((a, m)),
            audio_enabled=False,
            video_enabled=False,
        )
        self.assertFalse(live.start())
        self.assertFalse(live.is_active)
        self.assertTrue(any("GEMINI_API_KEY" in e for e in errors))
        self.assertEqual(states[-1], (False, False))

    def test_video_frame_streaming_diff_and_keepalive(self):
        executor, _ctrl, guard, _hl, _clr = _make_mock_executor()
        fake_session = FakeLiveAsyncSession()
        fake_client = FakeLiveClient(fake_session)
        # First frame sent immediately, next identical frames skipped until keepalive,
        # and a changed frame sent immediately.
        screen = _make_screen([(20, 20, 20), (20, 20, 20), (220, 140, 40), (220, 140, 40)])
        draw_grid_flags = []
        orig_capture = screen.capture

        def spy_capture(*args, **kwargs):
            draw_grid_flags.append(kwargs.get("draw_grid"))
            return orig_capture(*args, **kwargs)

        screen.capture = spy_capture

        live = GeminiLiveSession(
            os_executor=executor,
            safety=guard,
            api_key="AIza_test",
            screen=screen,
            client_factory=lambda _k: fake_client,
            audio_enabled=False,
            video_enabled=True,
            video_interval=0.05,
            video_keepalive=0.25,
        )
        self.assertTrue(live.start())
        self.assertTrue(live.wait_until_ready(timeout=3.0))

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and len(fake_session.realtime_inputs) < 3:
            time.sleep(0.03)
        live.stop(timeout=3.0)

        video_calls = [c for c in fake_session.realtime_inputs if "video" in c]
        self.assertGreaterEqual(len(video_calls), 3)
        self.assertTrue(draw_grid_flags)
        self.assertTrue(all(flag is True for flag in draw_grid_flags))
        for call in video_calls:
            self.assertNotIn("media", call)
            blob = call["video"]
            self.assertEqual(blob.mime_type, "image/jpeg")
            self.assertTrue(blob.data.startswith(b"\xff\xd8"))

    def test_audio_receive_multiple_parts_and_interruption_flushes_queue(self):
        executor, _ctrl, guard, _hl, _clr = _make_mock_executor()
        transcripts = []
        queue_sizes = {}
        interrupt_gate = None

        async def record_before_interrupt():
            queue_sizes["before_interrupt"] = live.speaker_queue.qsize()
            with live._playback_lock:
                live._playback_buffer.extend(b"\x01\x02" * 50)
            return _server_content_msg(interrupted=True)

        async def record_after_interrupt():
            queue_sizes["after_interrupt"] = live.speaker_queue.qsize()
            with live._playback_lock:
                queue_sizes["playback_after_interrupt"] = len(live._playback_buffer)
            return _server_content_msg(output_text="Sure, stopping now.", turn_complete=True)

        turn1 = [
            _server_content_msg(
                audio_chunks=[b"\x10\x00" * 40, b"\x20\x00" * 40],
                output_text="Let me explain ",
            ),
            record_before_interrupt,
            record_after_interrupt,
        ]
        fake_session = FakeLiveAsyncSession(turns=[turn1])
        fake_session.hold_open()
        fake_client = FakeLiveClient(fake_session)

        live = GeminiLiveSession(
            os_executor=executor,
            safety=guard,
            api_key="AIza_test",
            client_factory=lambda _k: fake_client,
            on_transcript=lambda role, text: transcripts.append((role, text)),
            audio_enabled=False,
            video_enabled=False,
        )
        self.assertTrue(live.start())
        self.assertTrue(live.wait_until_ready(timeout=3.0))

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and "after_interrupt" not in queue_sizes:
            time.sleep(0.02)
        live.stop(timeout=3.0)

        self.assertEqual(queue_sizes["before_interrupt"], 2)
        self.assertEqual(queue_sizes["after_interrupt"], 0)
        self.assertEqual(queue_sizes["playback_after_interrupt"], 0)
        self.assertEqual(live._interruption_count, 1)
        self.assertIn(("flux", "Let me explain"), transcripts)
        self.assertIn(("flux", "Sure, stopping now."), transcripts)

    def test_input_and_output_transcription_buffering_and_flush(self):
        executor, _ctrl, guard, _hl, _clr = _make_mock_executor()
        transcripts = []

        turn1 = [
            _server_content_msg(input_text="Dark mode "),
            _server_content_msg(input_text="kahan hai?"),
            _server_content_msg(output_text="Setting me "),
            _server_content_msg(output_text="upar right side mein hai.", turn_complete=True),
        ]
        fake_session = FakeLiveAsyncSession(turns=[turn1])
        fake_client = FakeLiveClient(fake_session)

        live = GeminiLiveSession(
            os_executor=executor,
            safety=guard,
            api_key="AIza_test",
            client_factory=lambda _k: fake_client,
            on_transcript=lambda role, text: transcripts.append((role, text)),
            audio_enabled=False,
            video_enabled=False,
        )
        self.assertTrue(live.start())
        self.assertTrue(live.wait_until_ready(timeout=3.0))

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and len(transcripts) < 2:
            time.sleep(0.02)
        live.stop(timeout=3.0)

        self.assertEqual(
            transcripts,
            [
                ("user", "Dark mode kahan hai?"),
                ("flux", "Setting me upar right side mein hai."),
            ],
        )

    def test_async_tool_calls_highlight_screen_and_function_response(self):
        executor, ctrl, guard, highlights, clears = _make_mock_executor()
        steps = []

        tool_msg = SimpleNamespace(
            server_content=None,
            tool_call_cancellation=None,
            tool_call=SimpleNamespace(
                function_calls=[
                    SimpleNamespace(
                        id="call-hl-1",
                        name="highlight_screen",
                        args={"x": 740, "y": 180, "label": "Click Dark Mode here", "width": 140, "height": 48, "duration": 8},
                    ),
                    SimpleNamespace(
                        id="call-click-2",
                        name="click",
                        args={"x": 500, "y": 500},
                    ),
                    SimpleNamespace(
                        id="call-clr-3",
                        name="clear_highlights",
                        args={},
                    ),
                ]
            ),
        )
        turn1 = [tool_msg, _server_content_msg(output_text="Highlighted and clicked.", turn_complete=True)]
        fake_session = FakeLiveAsyncSession(turns=[turn1])
        fake_session.hold_open()
        fake_client = FakeLiveClient(fake_session)

        live = GeminiLiveSession(
            os_executor=executor,
            safety=guard,
            api_key="AIza_test",
            screen=_make_screen([(30, 30, 30), (210, 150, 40)]),
            client_factory=lambda _k: fake_client,
            on_step=steps.append,
            audio_enabled=False,
            video_enabled=False,
        )
        live._POST_ACTION_SETTLE_INPUT_SEC = 0.01
        self.assertTrue(live.start())
        self.assertTrue(live.wait_until_ready(timeout=3.0))

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and len(fake_session.tool_responses) < 3:
            time.sleep(0.02)
        live.stop(timeout=3.0)

        self.assertEqual(len(highlights), 1)
        self.assertEqual(highlights[0]["x"], 740.0)
        self.assertEqual(highlights[0]["y"], 180.0)
        self.assertEqual(highlights[0]["label"], "Click Dark Mode here")
        self.assertEqual(len(clears), 1)
        ctrl.click.assert_called_once_with(500, 500, button="left", clicks=1, before_press=ANY)

        self.assertEqual(len(fake_session.tool_responses), 3)
        by_id = {resp.id: resp for resp in fake_session.tool_responses}
        self.assertEqual(by_id["call-hl-1"].name, "highlight_screen")
        self.assertTrue(by_id["call-hl-1"].response["ok"])
        self.assertEqual(by_id["call-click-2"].name, "click")
        self.assertTrue(by_id["call-click-2"].response["ok"])
        self.assertIn("screen_changed", by_id["call-click-2"].response)
        self.assertIn("diff_score", by_id["call-click-2"].response)
        self.assertEqual(by_id["call-clr-3"].name, "clear_highlights")
        self.assertTrue(by_id["call-clr-3"].response["ok"])
        self.assertTrue(any("Highlighted" in s for s in steps))

    def test_post_action_verification_frame_and_screen_changed_feedback(self):
        focused = {"name": "Search YouTube", "control_type": "Edit", "x": 460, "y": 55}
        executor, ctrl, guard, _hl, _clr = _make_mock_executor(focused_element=focused)
        # Seed baseline capture so 1st post-action capture sees unchanged (20,20,20) -> diff=0.0,
        # and 2nd post-action capture sees changed (220,180,50) -> changed=True.
        screen = _make_screen([(20, 20, 20), (20, 20, 20), (220, 180, 50)])
        screen.capture(draw_grid=True)  # baseline frame

        draw_grid_flags = []
        orig_capture = screen.capture

        def spy_capture(*args, **kwargs):
            draw_grid_flags.append(kwargs.get("draw_grid"))
            return orig_capture(*args, **kwargs)

        screen.capture = spy_capture

        tool_msg = SimpleNamespace(
            server_content=None,
            tool_call_cancellation=None,
            tool_call=SimpleNamespace(
                function_calls=[
                    SimpleNamespace(id="call-find", name="find_ui_elements", args={"query": "Search"}),
                    SimpleNamespace(id="call-miss-click", name="click", args={"x": 100, "y": 100}),
                    SimpleNamespace(id="call-el-click", name="click_element", args={"query": "Search YouTube"}),
                ]
            ),
        )
        fake_session = FakeLiveAsyncSession(turns=[[tool_msg]])
        fake_session.hold_open()
        fake_client = FakeLiveClient(fake_session)

        live = GeminiLiveSession(
            os_executor=executor,
            safety=guard,
            api_key="AIza_test",
            screen=screen,
            client_factory=lambda _k: fake_client,
            audio_enabled=False,
            video_enabled=False,
        )
        live._POST_ACTION_SETTLE_INPUT_SEC = 0.01
        self.assertTrue(live.start())
        self.assertTrue(live.wait_until_ready(timeout=3.0))

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and len(fake_session.tool_responses) < 3:
            time.sleep(0.02)
        live.stop(timeout=3.0)

        self.assertEqual(len(fake_session.tool_responses), 3)
        by_id = {resp.id: resp for resp in fake_session.tool_responses}

        # Non-visual tool does NOT attach screen_changed or send verification frame
        self.assertTrue(by_id["call-find"].response["ok"])
        self.assertNotIn("screen_changed", by_id["call-find"].response)

        # Unchanged click still forces a verification frame and reports screen_changed=False
        self.assertTrue(by_id["call-miss-click"].response["ok"])
        self.assertFalse(by_id["call-miss-click"].response["screen_changed"])
        self.assertEqual(by_id["call-miss-click"].response["diff_score"], 0.0)

        # Changed click_element forces a verification frame, reports screen_changed=True, preserves focused_element
        self.assertTrue(by_id["call-el-click"].response["ok"])
        self.assertTrue(by_id["call-el-click"].response["screen_changed"])
        self.assertGreater(by_id["call-el-click"].response["diff_score"], 50.0)
        self.assertEqual(by_id["call-el-click"].response["focused_element"], focused)

        # Exactly 2 forced post-action video frames sent (both using draw_grid=True)
        video_calls = [c for c in fake_session.realtime_inputs if "video" in c]
        self.assertEqual(len(video_calls), 2)
        self.assertEqual(draw_grid_flags, [True, True])
        for vc in video_calls:
            self.assertEqual(vc["video"].mime_type, "image/jpeg")
            self.assertTrue(vc["video"].data.startswith(b"\xff\xd8"))

    def test_speaker_echo_guard_suppresses_echo_allows_barge_in_and_passes_when_idle(self):
        executor, _ctrl, guard, _hl, _clr = _make_mock_executor()
        live = GeminiLiveSession(
            os_executor=executor,
            safety=guard,
            api_key="AIza_test",
            screen=_make_screen([(10, 10, 10)]),
            audio_enabled=False,
            video_enabled=False,
        )

        silent_pcm = np.zeros(1600, dtype="<i2").tobytes()
        low_echo_pcm = np.full(1600, 250, dtype="<i2").tobytes()   # rms ~0.0076 < 0.032
        loud_voice_pcm = np.full(1600, 6000, dtype="<i2").tobytes()  # rms ~0.183 >= 0.032

        self.assertFalse(live._should_send_mic_chunk(b"", now=10.0))

        # Speaker idle: ALL non-empty chunks pass (including silence for server-side VAD end-of-turn!)
        self.assertTrue(live._should_send_mic_chunk(silent_pcm, now=10.0))
        self.assertTrue(live._should_send_mic_chunk(low_echo_pcm, now=10.0))
        self.assertTrue(live._should_send_mic_chunk(loud_voice_pcm, now=10.0))

        # Speaker playing: suppress low-RMS echo & silence, allow loud user barge-in
        live._mark_speaker_active(now=100.0)
        self.assertFalse(live._should_send_mic_chunk(silent_pcm, now=100.1))
        self.assertFalse(live._should_send_mic_chunk(low_echo_pcm, now=100.2))
        self.assertTrue(live._should_send_mic_chunk(loud_voice_pcm, now=100.2))

        # After echo tail expires (0.45s), quiet frames pass again for normal VAD
        self.assertTrue(live._should_send_mic_chunk(low_echo_pcm, now=100.5))
        self.assertTrue(live._should_send_mic_chunk(silent_pcm, now=100.5))

        # Clearing speaker queue (e.g. on interruption) immediately lifts echo guard
        live._mark_speaker_active(now=200.0)
        self.assertFalse(live._should_send_mic_chunk(low_echo_pcm, now=200.1))
        live._clear_speaker_queue()
        self.assertEqual(live._speaker_active_until, 0.0)
        self.assertTrue(live._should_send_mic_chunk(low_echo_pcm, now=200.1))

    def test_send_text_mute_audio_stream_end_and_clean_stop(self):
        executor, _ctrl, guard, _hl, _clr = _make_mock_executor()
        states = []
        fake_session = FakeLiveAsyncSession()
        fake_client = FakeLiveClient(fake_session)

        live = GeminiLiveSession(
            os_executor=executor,
            safety=guard,
            api_key="AIza_test",
            client_factory=lambda _k: fake_client,
            on_state=lambda a, m: states.append((a, m)),
            audio_enabled=False,
            video_enabled=False,
        )
        self.assertTrue(live.start())
        self.assertTrue(live.wait_until_ready(timeout=3.0))

        self.assertTrue(live.send_text("Show me where Wi-Fi settings are"))
        live.set_muted(True)
        live.set_muted(True)  # Duplicate mute must NOT resend audio_stream_end
        live.set_muted(False)
        live.set_muted(True)  # Re-muting sends audio_stream_end once more

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and len(fake_session.realtime_inputs) < 3:
            time.sleep(0.02)

        live.stop(timeout=3.0)
        self.assertFalse(live.is_active)
        self.assertTrue(fake_session.closed)
        self.assertFalse(live.send_text("ignored after stop"))

        text_calls = [c for c in fake_session.realtime_inputs if "text" in c]
        end_calls = [c for c in fake_session.realtime_inputs if c.get("audio_stream_end") is True]
        self.assertEqual(text_calls, [{"text": "Show me where Wi-Fi settings are"}])
        self.assertEqual(len(end_calls), 2)
        self.assertEqual(states[0], (True, False))
        self.assertEqual(states[-1], (False, False))

    def test_resample_pcm16_converts_native_rate_to_16khz(self):
        src = np.linspace(-16000, 16000, 4800, dtype=np.int16)  # 100ms @ 48kHz
        out_bytes = _resample_pcm16(src, 48000, 16000)
        out_samples = np.frombuffer(out_bytes, dtype="<i2")
        self.assertEqual(len(out_samples), 1600)  # 100ms @ 16kHz
        self.assertLess(out_samples[0], -15000)
        self.assertGreater(out_samples[-1], 15000)


class RuntimeLiveIpcTests(unittest.TestCase):
    def test_runtime_live_toggle_chat_mute_highlight_abort_and_whisper_config_ipc(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_root = Path(tmpdir)
            fake_runtime_file = tmp_root / "backend" / "runtime.py"
            fake_runtime_file.parent.mkdir(parents=True, exist_ok=True)
            fake_runtime_file.write_text("", encoding="utf-8")

            script = f"""
import json
from backend import config, runtime as rt_mod

# Redirect .env writes into isolated temp directory so real .env is untouched
rt_mod.__file__ = {str(fake_runtime_file)!r}
config.TELEGRAM_ENABLED = False
config.WAKE_WORD_ENABLED = False
config.GEMINI_API_KEY = "AIza_test"
config.WHISPER_MODEL = "whisper-large-v3"
config.WHISPER_LANGUAGE = ""

sent_texts = []
stop_calls = []

class StubLiveSession:
    def __init__(self, *, os_executor, safety, api_key, model, on_transcript, on_state, on_step, on_error):
        self.os_executor = os_executor
        self.safety = safety
        self.api_key = api_key
        self.model = model
        self.on_transcript = on_transcript
        self.on_state = on_state
        self.on_step = on_step
        self.on_error = on_error
        self._active = False
        self._muted = False

    @property
    def is_active(self):
        return self._active

    def start(self):
        self._active = True
        self._muted = False
        self.on_state(True, False)
        return True

    def set_muted(self, muted):
        self._muted = bool(muted)
        self.on_state(self._active, self._muted)

    def send_text(self, text):
        sent_texts.append(text)
        self.on_transcript("flux", "Live echo: " + text)
        self.os_executor.execute("highlight_screen", {{"x": 320, "y": 240, "label": "Click here", "width": 120, "height": 50, "duration": 5}})
        return True

    def stop(self):
        stop_calls.append(True)
        was = self._active
        self._active = False
        self._muted = False
        if was:
            self.on_state(False, False)

rt_mod.GeminiLiveSession = StubLiveSession
raise SystemExit(rt_mod.main())
"""
            requests = [
                {"type": "get_config"},
                {"type": "save_config", "values": {"whisperModel": "whisper-large-v3-turbo", "whisperLanguage": "hi", "geminiLiveModel": "gemini-3.8-live"}},
                {"type": "save_config", "values": {"whisperModel": ""}},  # should default back to whisper-large-v3
                {"type": "live_toggle"},
                {"type": "live_mute", "muted": True},
                {"type": "chat", "text": "Where is Dark Mode?"},
                {"type": "abort"},
            ]
            result = subprocess.run(
                [sys.executable, "-u", "-c", script],
                input="\n".join(json.dumps(r) for r in requests) + "\n",
                cwd=Path(__file__).resolve().parents[1],
                env=dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONIOENCODING="utf-8"),
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=20,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            events = [json.loads(line) for line in result.stdout.splitlines()]

            config_events = [e["config"] for e in events if e.get("type") == "config_data"]
            self.assertGreaterEqual(len(config_events), 3)
            self.assertEqual(config_events[0]["whisperModel"], "whisper-large-v3")
            self.assertEqual(config_events[0]["whisperLanguage"], "")
            self.assertEqual(config_events[1]["whisperModel"], "whisper-large-v3-turbo")
            self.assertEqual(config_events[1]["whisperLanguage"], "hi")
            self.assertEqual(config_events[2]["whisperModel"], "whisper-large-v3")

            self.assertIn({"type": "live_state", "active": True, "muted": False}, events)
            self.assertIn({"type": "live_state", "active": True, "muted": True}, events)
            self.assertIn({"type": "message", "role": "flux", "text": "Live echo: Where is Dark Mode?"}, events)

            highlights = [e for e in events if e.get("type") == "guidance_highlight"]
            self.assertEqual(len(highlights), 1)
            self.assertEqual(
                highlights[0],
                {
                    "type": "guidance_highlight",
                    "x": 320.0,
                    "y": 240.0,
                    "width": 120.0,
                    "height": 50.0,
                    "label": "Click here",
                    "duration": 5.0,
                },
            )

            # Abort stops live session, emits guidance_clear and live_state(active=False, muted=False)
            self.assertIn({"type": "guidance_clear"}, events)
            self.assertIn({"type": "live_state", "active": False, "muted": False}, events)
            self.assertIn({"type": "state", "status": "paused"}, events)

            # Verify .env written cleanly inside temp dir
            env_text = (tmp_root / ".env").read_text(encoding="utf-8")
            self.assertIn("WHISPER_MODEL='whisper-large-v3'", env_text)
            self.assertIn("WHISPER_LANGUAGE='hi'", env_text)


if __name__ == "__main__":
    unittest.main()
