"""Unit tests for backend telemetry traces, secret redaction, and Runtime IPC trace emission.

NOTE: every fake credential below is assembled at runtime from two parts via _k().
This keeps full token-shaped literals out of the source so GitHub secret scanning
does not raise false-positive alerts. Do NOT merge the parts back into one literal.
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import MagicMock

from backend.os_control import AbortRequested, OSExecutor, SafetyGuard
from backend.os_control.windows_input import WindowsController
from backend.telemetry import (
    VALID_CATEGORIES,
    VALID_LEVELS,
    get_trace_sink,
    redact_secrets,
    set_trace_sink,
    trace,
)

EXPECTED_TRACE_KEYS = {"type", "category", "level", "stage", "detail", "meta", "ts"}


def _k(*parts):
    """Join parts into one fake secret at runtime (keeps source free of full token patterns)."""
    return "".join(parts)


class TelemetryHelperTests(unittest.TestCase):
    def setUp(self):
        self._prev_sink = get_trace_sink()
        set_trace_sink(None)

    def tearDown(self):
        set_trace_sink(self._prev_sink)

    def test_trace_payload_structure_and_normalization(self):
        captured = []
        sink = captured.append
        set_trace_sink(sink)
        self.assertIs(get_trace_sink(), sink)

        event = trace(
            "voice",
            "mic_recorded",
            "Recorded 2s audio",
            level="OK",
            meta={"peak": 0.42, "rms": 0.12, "is_silence": False},
        )
        self.assertIsNotNone(event)
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0], event)
        self.assertEqual(set(event.keys()), EXPECTED_TRACE_KEYS)
        self.assertEqual(event["type"], "trace")
        self.assertEqual(event["category"], "VOICE")
        self.assertEqual(event["level"], "ok")
        self.assertEqual(event["stage"], "mic_recorded")
        self.assertEqual(event["detail"], "Recorded 2s audio")
        self.assertEqual(event["meta"], {"peak": 0.42, "rms": 0.12, "is_silence": False})
        self.assertIsInstance(event["ts"], int)
        self.assertGreater(event["ts"], 1_700_000_000_000)

        # Invalid category falls back to IPC (or ERROR when level == "error"); invalid level -> "info"
        fallback_info = trace("UNKNOWN_CAT", "custom", "hello", level="verbose")
        self.assertEqual(fallback_info["category"], "IPC")
        self.assertEqual(fallback_info["level"], "info")
        self.assertEqual(fallback_info["meta"], {})

        fallback_err = trace("UNKNOWN_CAT", "boom", "failed", level="error")
        self.assertEqual(fallback_err["category"], "ERROR")
        self.assertEqual(fallback_err["level"], "error")

    def test_trace_redacts_api_keys_and_secrets(self):
        captured = []
        set_trace_sink(captured.append)

        gemini_key = _k("AIza", "SyD9876543210SecretGeminiKeyXYZ")
        groq_key = _k("gsk", "_", "AbCdEfGhIjKlMnOpQrStUvWxYz123456")
        nvidia_key = _k("nvapi", "-", "ZzYyXxWwVvUuTtSsRrQqPpOoNnMm1234")
        openai_key = _k("sk", "-", "proj1234567890abcdef1234567890")
        telegram_token = _k("123456789", ":", "AAH_", "abcdefghijklmnopqrstuvwxyz12345")
        bearer_secret = _k("tok_", "SuperSecretBearer999")
        query_secret = _k("MySecret", "QueryKey987")
        openweather_secret = _k("owm_", "secret_value_999")

        detail = (
            f"gemini={gemini_key} groq={groq_key} nvidia={nvidia_key} "
            f"openai={openai_key} tg={telegram_token} "
            f"Authorization: Bearer {bearer_secret} "
            f"url=https://api.example.com/v1?api_key={query_secret}&x=1"
        )
        event = trace(
            "AI",
            f"err_{groq_key}",
            detail,
            level="error",
            meta={
                "geminiApiKey": gemini_key,
                "groq_api_key": groq_key,
                "nvidia_token": nvidia_key,
                "password": "hunter2_secret_password",
                "nested": {
                    "secret_value": openweather_secret,
                    "notes": [f"contains {gemini_key}", f"and {nvidia_key}"],
                },
                "safe_model": "gemini-3.1-flash-lite",
                "nan_val": float("nan"),
                "inf_val": float("inf"),
            },
        )
        self.assertEqual(len(captured), 1)
        serialized = json.dumps(event)

        for secret in (
            gemini_key,
            groq_key,
            nvidia_key,
            openai_key,
            telegram_token,
            bearer_secret,
            query_secret,
            openweather_secret,
            "hunter2_secret_password",
        ):
            self.assertNotIn(secret, serialized, f"Secret leaked into trace event: {secret}")

        self.assertEqual(event["meta"]["geminiApiKey"], "[REDACTED]")
        self.assertEqual(event["meta"]["groq_api_key"], "[REDACTED]")
        self.assertEqual(event["meta"]["nvidia_token"], "[REDACTED]")
        self.assertEqual(event["meta"]["password"], "[REDACTED]")
        self.assertEqual(event["meta"]["nested"]["secret_value"], "[REDACTED]")
        self.assertEqual(event["meta"]["safe_model"], "gemini-3.1-flash-lite")
        self.assertEqual(event["meta"]["nan_val"], "nan")
        self.assertEqual(event["meta"]["inf_val"], "inf")
        self.assertIn("[REDACTED]", redact_secrets(f"key={gemini_key}"))

    def test_trace_redacts_synthetic_email_token_password_and_otp_markers(self):
        captured = []
        set_trace_sink(captured.append)

        email_marker = "phase6_audit_user@example.test"
        token_marker = _k("tok_", "Phase6AuditToken9988")
        password_marker = "P6_SuperPass_441!"
        otp_marker = "739284"

        event = trace(
            "OS",
            "audit_check",
            f"user={email_marker} token={token_marker} password={password_marker} otp={otp_marker}",
            meta={
                "email": email_marker,
                "otp": otp_marker,
                "note": f"Verification code: {otp_marker} for {email_marker}",
                "url": f"https://example.test/auth?token={token_marker}&otp={otp_marker}",
            },
        )
        serialized = json.dumps(event)
        for marker in (email_marker, token_marker, password_marker, otp_marker):
            self.assertNotIn(marker, serialized)

    def test_trace_never_raises_when_sink_fails(self):
        def broken_sink(_event):
            raise RuntimeError("sink exploded")

        set_trace_sink(broken_sink)
        event = trace("IPC", "ping", "still safe")
        self.assertIsNotNone(event)
        self.assertEqual(event["stage"], "ping")

    def test_trace_thread_safety(self):
        lock = threading.Lock()
        captured = []

        def sink(ev):
            with lock:
                captured.append(ev)

        set_trace_sink(sink)
        threads = [
            threading.Thread(
                target=lambda idx=i: [
                    trace("LIVE", "audio_in", f"worker={idx} seq={j}", meta={"idx": idx, "j": j})
                    for j in range(15)
                ]
            )
            for i in range(6)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)
        self.assertEqual(len(captured), 90)
        for ev in captured:
            self.assertEqual(set(ev.keys()), EXPECTED_TRACE_KEYS)

    def test_os_executor_and_safety_guard_emit_traces(self):
        captured = []
        set_trace_sink(captured.append)

        cursor_pos = [(100, 100)]
        guard = SafetyGuard(mouse_takeover_enabled=True, cursor_provider=lambda: cursor_pos[0])
        ctrl = MagicMock(spec=WindowsController)
        ctrl.safety = guard
        ctrl.get_active_window.return_value = {"title": "Desktop", "hwnd": 1}

        executor = OSExecutor(controller=ctrl, safety=guard)
        ok_res = executor.execute("highlight_screen", {"x": 500, "y": 400, "label": "Click here"})
        self.assertTrue(ok_res["ok"])
        bad_res = executor.execute("nonexistent_tool", {})
        self.assertFalse(bad_res["ok"])

        # Trigger mouse takeover abort
        guard.record_agent_cursor(100, 100)
        cursor_pos[0] = (600, 600)
        with self.assertRaises(AbortRequested):
            executor.execute("clear_highlights", {})

        os_ok = [e for e in captured if e["category"] == "OS" and e["stage"] == "highlight_screen"]
        os_err = [e for e in captured if e["category"] == "OS" and e["stage"] == "nonexistent_tool"]
        takeover = [e for e in captured if e["category"] == "ERROR" and e["stage"] == "mouse_takeover"]
        self.assertEqual(len(os_ok), 1)
        self.assertEqual(os_ok[0]["level"], "ok")
        self.assertEqual(len(os_err), 1)
        self.assertEqual(os_err[0]["level"], "error")
        self.assertGreaterEqual(len(takeover), 1)
        self.assertEqual(takeover[0]["level"], "error")


class RuntimeTelemetryTests(unittest.TestCase):
    def test_runtime_emits_traces_for_chat_get_config_save_config_and_live_toggle_without_leaking_keys(self):
        init_gemini = _k("AIza", "SyInitGeminiSecretKey11111")
        init_groq = _k("gsk", "_", "InitGroqSecretKey222222222")
        init_nvidia = _k("nvapi", "-", "InitNvidiaSecretKey33333")
        init_owm = _k("OpenWeather", "InitSecret44444")

        saved_gemini = _k("AIza", "SySavedGeminiSecretKey99999")
        saved_groq = _k("gsk", "_", "SavedGroqSecretKey888888888")
        saved_nvidia = _k("nvapi", "-", "SavedNvidiaSecretKey77777")
        saved_owm = _k("OpenWeather", "SavedSecret66666")
        city_embedded_key = _k("AIza", "SyAccidentalCityKey55555")
        chat_embedded_key = _k("gsk", "_", "AccidentalChatKey444444444")

        all_secrets = [
            init_gemini,
            init_groq,
            init_nvidia,
            init_owm,
            saved_gemini,
            saved_groq,
            saved_nvidia,
            saved_owm,
            city_embedded_key,
            chat_embedded_key,
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_root = Path(tmpdir)
            fake_runtime_file = tmp_root / "backend" / "runtime.py"
            fake_runtime_file.parent.mkdir(parents=True, exist_ok=True)
            fake_runtime_file.write_text("", encoding="utf-8")

            script = f"""
from backend import config, runtime as rt_mod
from backend.ai.router import HybridRouter
from backend.services.groq_service import GroqService
from backend.telemetry import trace

rt_mod.__file__ = {str(fake_runtime_file)!r}
config.TELEGRAM_ENABLED = False
config.WAKE_WORD_ENABLED = False
config.GEMINI_API_KEY = {init_gemini!r}
config.GROQ_API_KEY = {init_groq!r}
config.NVIDIA_API_KEY = {init_nvidia!r}
config.OPENWEATHER_API_KEY = {init_owm!r}

HybridRouter.classify = lambda self, *args, **kwargs: "chat"
GroqService.ask = lambda self, prompt, system_prompt=None: "Telemetry test reply"

class StubLiveSession:
    def __init__(self, *, os_executor, safety, api_key, model, on_transcript, on_state, on_step, on_error):
        self.model = model
        self.on_state = on_state
        self._active = False

    @property
    def is_active(self):
        return self._active

    def start(self):
        self._active = True
        trace("LIVE", "connected", "Connected stub live session", level="ok", meta={{"model": self.model}})
        self.on_state(True, False)
        return True

    def stop(self):
        was = self._active
        self._active = False
        if was:
            trace("LIVE", "disconnected", "Disconnected stub live session", level="info", meta={{"model": self.model}})
            self.on_state(False, False)

rt_mod.GeminiLiveSession = StubLiveSession
raise SystemExit(rt_mod.main())
"""
            requests = [
                {"type": "get_config"},
                {
                    "type": "save_config",
                    "values": {
                        "visionProvider": "auto",
                        "geminiApiKey": saved_gemini,
                        "groqApiKey": saved_groq,
                        "nvidiaApiKey": saved_nvidia,
                        "openweatherApiKey": saved_owm,
                        "defaultCity": f"Nagpur {city_embedded_key}",
                    },
                },
                {"type": "live_toggle"},
                {"type": "live_toggle"},
                {"type": "chat", "text": f"Explain stars with {chat_embedded_key}"},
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
            self.assertEqual(events[0], {"type": "ready"})

            traces = [e for e in events if e.get("type") == "trace"]
            self.assertGreaterEqual(len(traces), 8)

            # Verify strict payload schema on every single trace event
            for ev in traces:
                self.assertEqual(set(ev.keys()), EXPECTED_TRACE_KEYS)
                self.assertEqual(ev["type"], "trace")
                self.assertIn(ev["category"], VALID_CATEGORIES)
                self.assertIn(ev["level"], VALID_LEVELS)
                self.assertIsInstance(ev["stage"], str)
                self.assertIsInstance(ev["detail"], str)
                self.assertIsInstance(ev["meta"], dict)
                self.assertIsInstance(ev["ts"], int)

            # Verify NO secret appears in ANY trace event
            traces_blob = json.dumps(traces)
            for secret in all_secrets:
                self.assertNotIn(secret, traces_blob, f"Secret leaked into Runtime trace: {secret}")

            # Verify expected stages were emitted
            stages = [(t["category"], t["stage"]) for t in traces]
            self.assertIn(("IPC", "reload"), stages)
            self.assertIn(("IPC", "req:get_config"), stages)
            self.assertIn(("IPC", "req:save_config"), stages)
            self.assertIn(("IPC", "req:chat"), stages)
            self.assertIn(("AI", "router"), stages)
            self.assertIn(("AI", "chat"), stages)
            self.assertGreaterEqual(stages.count(("IPC", "req:live_toggle")), 2)
            self.assertIn(("LIVE", "connected"), stages)
            self.assertIn(("LIVE", "disconnected"), stages)

            save_traces = [t for t in traces if t["stage"] == "req:save_config"]
            self.assertEqual(len(save_traces), 1)
            self.assertIn("geminiApiKey=[REDACTED]", save_traces[0]["detail"])
            self.assertIn("groqApiKey=[REDACTED]", save_traces[0]["detail"])
            self.assertIn("nvidiaApiKey=[REDACTED]", save_traces[0]["detail"])
            self.assertIn("openweatherApiKey=[REDACTED]", save_traces[0]["detail"])

            # Verify save_config wrote to isolated temp .env only
            env_file = tmp_root / ".env"
            self.assertTrue(env_file.is_file())


if __name__ == "__main__":
    unittest.main()