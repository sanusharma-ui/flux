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
from unittest.mock import MagicMock, patch

from google.genai import types
import numpy as np
from PIL import Image

from backend import config
from backend.ai import GeminiLiveSession
from backend.ai.live_session import _resample_pcm16
from backend.os_control import OSExecutor, SafetyGuard, ScreenCapture, TOOL_DECLARATIONS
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


def _make_mock_executor():
    guard = SafetyGuard(mouse_takeover_enabled=False)
    ctrl = MagicMock(spec=WindowsController)
    ctrl.safety = guard
    ctrl.click.return_value = (960, 540)
    ctrl.get_active_window.return_value = {"title": "Settings", "hwnd": 1}
    highlights = []
    clears = []
    executor = OSExecutor(
        controller=ctrl,
        safety=guard,
        on_highlight=lambda payload: highlights.append(payload),
        on_clear_highlights=lambda: clears.append(True),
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
        self.assertEqual(len(decls), len(TOOL_DECLARATIONS))
        self.assertEqual(len(decls), 16)
        for decl in decls:
            self.assertEqual(decl.behavior, types.Behavior.NON_BLOCKING)
        sys_text = cfg.system_instruction.parts[0].text
        self.assertIn("highlight_screen", sys_text)
        self.assertIn("Hindi", sys_text)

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
            client_factory=lambda _k: fake_client,
            on_step=steps.append,
            audio_enabled=False,
            video_enabled=False,
        )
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
        ctrl.click.assert_called_once_with(500, 500, button="left", clicks=1)

        self.assertEqual(len(fake_session.tool_responses), 3)
        by_id = {resp.id: resp for resp in fake_session.tool_responses}
        self.assertEqual(by_id["call-hl-1"].name, "highlight_screen")
        self.assertTrue(by_id["call-hl-1"].response["ok"])
        self.assertEqual(by_id["call-click-2"].name, "click")
        self.assertTrue(by_id["call-click-2"].response["ok"])
        self.assertEqual(by_id["call-clr-3"].name, "clear_highlights")
        self.assertTrue(by_id["call-clr-3"].response["ok"])
        self.assertTrue(any("Highlighted" in s for s in steps))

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
