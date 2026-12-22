"""Private JSON-lines bridge between Electron FLUX HUD and Python backend runtime."""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading

from dotenv import set_key
from PyQt5.QtCore import QObject, QThread, pyqtSignal
from PyQt5.QtWidgets import QApplication

from backend import config
from backend.ai import GeminiLiveSession
from backend.os_control import OSExecutor, SafetyGuard, ScreenCapture, WindowsController
from backend.services.agent import FluxAgent
from backend.services.groq_service import GroqService, is_ai_error
from backend.services.screenshot import capture_primary_screen
from backend.voiceEngine.stt import listen_command, wake_word_loop
from backend.services.telegram_access import TelegramWorker
from backend.services.weather import WeatherService
from backend.settings_dialog import SettingsDialog
from backend.telemetry import set_trace_sink, trace


class Job(QThread):
    done = pyqtSignal(object, object)

    def __init__(self, action):
        super().__init__()
        self.action = action

    def run(self):
        try:
            self.done.emit(self.action(), None)
        except Exception as exc:
            self.done.emit(None, str(exc))


class WakeWordListener:
    def __init__(self, detected, error):
        self.detected = detected
        self.error = error
        self.stop_event = threading.Event()
        self.paused_event = threading.Event()
        self.thread = threading.Thread(target=self.run, name="wake-word-listener", daemon=True)

    def start(self):
        self.thread.start()

    def run(self):
        wake_word_loop(self.stop_event, self.paused_event, self.detected, self.error)

    def pause(self):
        self.paused_event.set()

    def resume(self):
        self.paused_event.clear()

    def stop(self):
        self.stop_event.set()
        self.paused_event.clear()


class Runtime(QObject):
    incoming = pyqtSignal(object)
    wake_detected_signal = pyqtSignal(str)
    wake_error_signal = pyqtSignal(str)

    def __init__(self, emit):
        super().__init__()
        self._raw_emit = emit
        self._emit_lock = threading.Lock()
        self.jobs = set()
        self.busy = False
        self.paused = False
        self.active_job_id = 0
        self.closing = False
        self.telegram = None
        self.live_session = None
        self.live_active = False
        self.live_muted = False
        self._live_generation = None
        self._live_lock = threading.Lock()
        self._ready_emitted = False
        self.reload()
        self.wake_detected_signal.connect(self.wake_detected)
        self.wake_error_signal.connect(self.wake_error)
        self.wake_listener = WakeWordListener(self.wake_detected_signal.emit, self.wake_error_signal.emit)
        self.incoming.connect(self.request)
        if config.TELEGRAM_ENABLED:
            self.toggle_telegram()
        self.emit({"type": "ready"})
        self._ready_emitted = True
        set_trace_sink(self.emit)
        self._trace_runtime_config()
        if config.WAKE_WORD_ENABLED:
            self.wake_listener.start()

    def emit(self, event):
        with self._emit_lock:
            self._raw_emit(event)

    def reload(self):
        os.environ.setdefault("FLUX_CDP_READONLY", "1")
        if self.live_session is not None or self.live_active:
            self.stop_live(emit_message=False)
        self.safety = SafetyGuard(
            mouse_takeover_enabled=config.FLUX_MOUSE_TAKEOVER_GUARD,
            confirm_sensitive=config.FLUX_CONFIRM_SENSITIVE,
        )
        self.screen = ScreenCapture()
        self.controller = WindowsController(safety=self.safety)
        self.os_executor = OSExecutor(
            controller=self.controller,
            safety=self.safety,
            on_action_point=self._emit_action_point,
            on_highlight=self._emit_guidance_highlight,
            on_clear_highlights=self._emit_guidance_clear,
            screen=self.screen,
        )
        self.groq = GroqService()
        self.agent = FluxAgent(
            groq=self.groq,
            safety=self.safety,
            screen=self.screen,
            os_executor=self.os_executor,
            on_step=self._emit_step,
        )
        if self._ready_emitted:
            self._trace_runtime_config()

    def _trace_runtime_config(self):
        gemini_state = "SET" if config.GEMINI_API_KEY else "MISSING"
        nvidia_state = "SET" if config.NVIDIA_API_KEY else "MISSING"
        groq_state = "SET" if config.GROQ_API_KEY else "MISSING"
        weather_state = "SET" if config.OPENWEATHER_API_KEY else "MISSING"
        trace(
            "IPC",
            "reload",
            (
                f"Providers loaded | vision={config.VISION_PROVIDER} | "
                f"Gemini={gemini_state} ({config.GEMINI_MODEL}, live={config.GEMINI_LIVE_MODEL}) | "
                f"NVIDIA={nvidia_state} ({config.NVIDIA_MODEL}) | "
                f"Groq={groq_state} ({config.GROQ_MODEL}, whisper={config.WHISPER_MODEL})"
            ),
            level="ok",
            meta={
                "vision_provider": config.VISION_PROVIDER,
                "gemini": gemini_state,
                "gemini_model": config.GEMINI_MODEL,
                "gemini_live_model": config.GEMINI_LIVE_MODEL,
                "nvidia": nvidia_state,
                "nvidia_model": config.NVIDIA_MODEL,
                "groq": groq_state,
                "groq_model": config.GROQ_MODEL,
                "whisper_model": config.WHISPER_MODEL,
                "openweather": weather_state,
            },
        )

    def _trace_request(self, kind, request):
        stage = f"req:{kind or 'unknown'}"
        if kind == "save_config":
            values = request.get("values")
            if isinstance(values, dict):
                secret_fields = {"nvidiaApiKey", "geminiApiKey", "groqApiKey", "openweatherApiKey"}
                safe_summary = []
                updated_fields = []
                for field in sorted(values.keys()):
                    updated_fields.append(field)
                    raw = values.get(field)
                    if field in secret_fields or any(tok in field.lower() for tok in ("key", "token", "secret", "password")):
                        safe_summary.append(f"{field}={'[REDACTED]' if str(raw or '').strip() else 'CLEARED'}")
                    else:
                        safe_summary.append(f"{field}={raw}")
                trace(
                    "IPC",
                    stage,
                    f"Saving config ({len(updated_fields)} fields): {', '.join(safe_summary)}",
                    level="info",
                    meta={"fields": updated_fields},
                )
            else:
                trace("IPC", stage, "save_config received (empty payload)", level="warn")
        elif kind == "list_nvidia_models":
            has_key = bool(str(request.get("apiKey") or config.NVIDIA_API_KEY).strip())
            trace(
                "IPC",
                stage,
                f"Listing live NVIDIA NIM vision models (key={'SET' if has_key else 'MISSING'})",
                level="info",
                meta={"key_set": has_key},
            )
        elif kind == "chat":
            text = str(request.get("text") or "").strip()
            trace("IPC", stage, "Chat request received", level="info", meta={"chars": len(text)})
        elif kind == "live_mute":
            muted = bool(request.get("muted", False))
            trace("IPC", stage, f"Live mute -> {muted}", level="info", meta={"muted": muted})
        else:
            trace("IPC", stage, f"Incoming IPC command: {kind}", level="info")

    def _emit_action_point(self, nx, ny, tool):
        if not self.closing and not self.safety.is_aborted:
            self.emit({"type": "action_point", "x": round(float(nx), 2), "y": round(float(ny), 2), "tool": str(tool)})

    def _emit_guidance_highlight(self, payload):
        if not self.closing and not self.safety.is_aborted and isinstance(payload, dict):
            self.emit({
                "type": "guidance_highlight",
                "x": round(float(payload.get("x", 500)), 2),
                "y": round(float(payload.get("y", 500)), 2),
                "width": round(float(payload.get("width", 110)), 2),
                "height": round(float(payload.get("height", 55)), 2),
                "label": str(payload.get("label", "")),
                "duration": round(float(payload.get("duration", 6)), 2),
            })

    def _emit_guidance_clear(self):
        self.emit({"type": "guidance_clear"})

    def _emit_live_state(self, active, muted):
        self.emit({"type": "live_state", "active": bool(active), "muted": bool(muted) if active else False})

    def _emit_step(self, text):
        if not self.closing and not self.safety.is_aborted:
            self.state("working")
            self.message(text, "system")

    def message(self, text, role="system"):
        self.emit({"type": "message", "role": role, "text": str(text)})

    def state(self, status):
        self.emit({"type": "state", "status": status})

    def job(self, action, callback):
        self.active_job_id += 1
        job_id = self.active_job_id
        job = Job(action)
        self.jobs.add(job)
        job.done.connect(lambda result, error: self._on_job_done(job_id, callback, result, error))
        job.finished.connect(lambda: self.finished(job))
        job.start()

    def _detached_job(self, action, callback):
        """Run a background helper (like listing models) without clobbering active_job_id or busy."""
        job = Job(action)
        self.jobs.add(job)
        job.done.connect(callback)
        job.finished.connect(lambda: self.finished(job))
        job.start()

    def _on_job_done(self, job_id, callback, result, error):
        if job_id == self.active_job_id:
            callback(result, error)

    def finished(self, job):
        self.jobs.discard(job)
        job.deleteLater()
        if self.closing:
            self.shutdown()

    def reply(self, result, error, remote=None):
        self.busy = False
        if not error and is_ai_error(result):
            error = result
        if error:
            trace("ERROR", "reply_error", str(error), level="error")
        self.message(error or result, "system" if error else "flux")
        self.state("paused" if self.paused else ("error" if error else "idle"))
        if not self.paused:
            self.wake_listener.resume()
        if remote:
            remote.finish(error or result)

    def command(self, text, remote=None, source="chat"):
        context = f"telegram:{remote.user_id}" if remote else "desktop"
        if self.safety.has_conflicting_owner(context):
            msg = "FLUX is currently controlled by another active session. Please try again later."
            if remote:
                remote.finish(msg)
            else:
                self.message(msg, "system")
            return
        self.busy = True
        self.state("thinking")
        gen = self.safety.acquire_lease(context)

        def run_bound():
            try:
                with self.safety.bind_task(gen, owner=context):
                    try:
                        return self.agent.handle(text, context=context, source=source)
                    except TypeError:
                        return self.agent.handle(text, context=context)
            finally:
                self.safety.release_lease(context, gen)

        self.job(run_bound, lambda result, error: self.reply(result, error, remote))

    def heard(self, text, error):
        self.busy = False
        if error or not text:
            self.reply("No speech recognized. Please try again.", error)
            return
        self.message(text, "user")
        self.command(text, source="voice")

    def wake_detected(self, transcript):
        if self.closing or self.busy or self.paused or self.live_active:
            if not self.paused and not self.live_active:
                self.wake_listener.resume()
            return
        trace("VOICE", "wake_word", f'Wake word detected: "{transcript}"', level="ok", meta={"transcript": transcript})
        self.message(f"Wake word detected: {transcript}", "system")
        self.busy = True
        self.state("listening")
        self.job(listen_command, self.heard)

    def wake_error(self, error):
        if not self.closing:
            trace("VOICE", "wake_error", f"Wake-word microphone error: {error}", level="error")
            self.message(f"Wake-word microphone: {error}")

    def _create_live_session(self):
        return GeminiLiveSession(
            os_executor=self.os_executor,
            safety=self.safety,
            api_key=config.GEMINI_API_KEY,
            model=config.GEMINI_LIVE_MODEL,
            on_transcript=self._on_live_transcript,
            on_state=self._on_live_state,
            on_step=self._emit_step,
            on_error=self._on_live_error,
        )

    def _on_live_transcript(self, role, text):
        if not self.closing and text:
            self.message(text, role if role in {"user", "flux", "system"} else "flux")

    def _on_live_error(self, text):
        if not self.closing and text:
            self.message(text, "system")

    def _on_live_state(self, active, muted):
        with self._live_lock:
            prev_active = self.live_active
            prev_muted = self.live_muted
            self.live_active = bool(active)
            self.live_muted = bool(muted) if self.live_active else False
            if not self.live_active:
                self.live_session = None
                if self._live_generation is not None:
                    self.safety.release_lease("live", self._live_generation)
                    self._live_generation = None
            cur_active = self.live_active
            cur_muted = self.live_muted

        if not self.closing and (cur_active != prev_active or cur_muted != prev_muted):
            self._emit_live_state(cur_active, cur_muted)
            if prev_active and not cur_active:
                self._emit_guidance_clear()
                if not self.paused and not self.busy:
                    self.wake_listener.resume()
                    self.state("idle")

    def start_live(self):
        if self.closing:
            return
        if self.live_session and self.live_session.is_active:
            self._emit_live_state(True, self.live_muted)
            return
        if self.paused:
            self._emit_live_state(False, False)
            self.message("FLUX is paused. Click Resume to start Live Mode.")
            return
        if self.busy:
            self._emit_live_state(False, False)
            self.message("FLUX is busy. Wait for the current task or press Stop before starting Live Mode.")
            return

        self.wake_listener.pause()
        try:
            live_gen = self.safety.acquire_lease("live")
        except Exception:
            self._emit_live_state(False, False)
            self.message("FLUX desktop input is currently owned by another active task.")
            return
        self._live_generation = live_gen
        session = self._create_live_session()
        with self._live_lock:
            self.live_session = session

        if session.start():
            need_emit = False
            with self._live_lock:
                if not self.live_active or self.live_muted:
                    self.live_active = True
                    self.live_muted = False
                    need_emit = True
            if need_emit:
                self._emit_live_state(True, False)
            self.state("listening")
            self.message("Live Mode active (screen + voice).", "system")
        else:
            self.safety.release_lease("live", live_gen)
            self._live_generation = None
            with self._live_lock:
                self.live_session = None
                self.live_active = False
                self.live_muted = False
            self._emit_live_state(False, False)
            if not self.paused and not self.closing:
                self.wake_listener.resume()

    def stop_live(self, emit_message=False):
        with self._live_lock:
            session = self.live_session
            was_active = self.live_active or bool(session and session.is_active)
            self.live_session = None
            self.live_active = False
            self.live_muted = False
            live_gen = self._live_generation
            self._live_generation = None

        if live_gen is not None:
            self.safety.release_lease("live", live_gen)

        if session is not None:
            try:
                session.stop()
            except Exception:
                pass

        self._emit_guidance_clear()
        self._emit_live_state(False, False)
        if not self.closing and not self.paused and not self.busy:
            self.wake_listener.resume()
            self.state("idle")
        if emit_message and was_active and not self.closing:
            self.message("Live Mode stopped.", "system")

    def toggle_live(self):
        if self.live_active or (self.live_session and self.live_session.is_active):
            self.stop_live(emit_message=True)
        else:
            self.start_live()

    def set_live_muted(self, muted):
        target = bool(muted)
        with self._live_lock:
            session = self.live_session
            active = self.live_active and bool(session and session.is_active)
        if active and session is not None:
            session.set_muted(target)
            need_emit = False
            with self._live_lock:
                if self.live_active and self.live_muted != target:
                    self.live_muted = target
                    need_emit = True
            if need_emit:
                self._emit_live_state(True, target)
        else:
            with self._live_lock:
                self.live_muted = False
            self._emit_live_state(False, False)

    def request(self, request):
        if not isinstance(request, dict):
            return
        kind = request.get("type")
        if kind == "shutdown":
            self.closing = True
            if not self.jobs:
                self.safety.abort("Shutting down FLUX.")
            self.stop_live(emit_message=False)
            self.shutdown()
            return
        self._trace_request(kind, request)
        if kind == "abort":
            self.active_job_id += 1
            self.safety.abort("FLUX halted by emergency stop.")
            self.busy = False
            self.paused = True
            self.stop_live(emit_message=False)
            self.wake_listener.pause()
            self.state("paused")
            self.message("FLUX halted by emergency stop. Click Resume when ready.")
            return
        if kind == "pause":
            self.paused = True
            if self.busy:
                self.active_job_id += 1
                self.safety.abort("FLUX paused by user.")
                self.busy = False
            self.stop_live(emit_message=False)
            self.wake_listener.pause()
            self.state("paused")
            self.message("FLUX paused.")
            return
        if kind == "resume":
            self.paused = False
            self.safety.reset()
            if not self.busy:
                self.wake_listener.resume()
                self.state("idle")
            self.message("FLUX resumed.")
            return
        if kind == "live_stop":
            self.stop_live(emit_message=True)
            return
        if kind == "live_mute":
            self.set_live_muted(bool(request.get("muted", False)))
            return
        if kind == "live_toggle":
            self.toggle_live()
            return
        if kind == "live_start":
            self.start_live()
            return
        if kind == "status":
            self.emit({
                "type": "status",
                "paused": self.paused,
                "busy": self.busy,
                "telegram": bool(self.telegram),
                "live": self.live_active,
                "liveMuted": self.live_muted,
            })
            return
        if kind == "get_config":
            self.emit({"type": "config_data", "config": self._current_config_payload()})
            return
        if kind == "save_config":
            values = request.get("values")
            if isinstance(values, dict):
                self._save_config_values(values)
            return
        if kind == "test_keys":
            if self.closing or self.busy:
                self.emit({"type": "keys_test_result", "ok": False, "detail": "FLUX is busy; wait for current task."})
                return
            self.busy = True
            self.state("thinking")
            self.job(self._run_keys_test, self._finish_keys_test)
            return
        if kind == "list_nvidia_models":
            key = str(request.get("apiKey") or config.NVIDIA_API_KEY).strip()
            self._detached_job(
                lambda: self._fetch_nvidia_models(key),
                lambda result, error: self.emit({
                    "type": "nvidia_models",
                    "models": result if isinstance(result, list) else [],
                    "error": str(error or ""),
                }),
            )
            return
        if self.closing or self.busy:
            self.message("FLUX is busy. Please wait for the current task or press Stop.")
            return
        if kind == "settings":
            self.busy = True
            self.state("working")
            dialog = SettingsDialog()
            if dialog.exec_():
                self.reload()
                if self.telegram:
                    self.telegram.stop()
                    self.message("Telegram disconnecting; reconnect to apply saved settings.")
                self.message("Backend settings saved.")
            self.busy = False
            self.state("paused" if self.paused else "idle")
            return
        if kind == "telegram":
            self.toggle_telegram()
            return
        if self.paused:
            self.message("FLUX is paused. Click Resume to run commands.")
            return
        if kind == "chat":
            text = request.get("text")
            if isinstance(text, str) and text.strip() and len(text) <= 4000:
                cleaned = text.strip()
                if self.live_session and self.live_session.is_active:
                    self.live_session.send_text(cleaned)
                else:
                    self.command(cleaned)
        elif kind == "listen":
            if self.live_session and self.live_session.is_active:
                self.message("Live Mode is already listening on your microphone.", "system")
                return
            self.wake_listener.pause()
            self.busy = True
            self.state("listening")
            self.job(listen_command, self.heard)
        elif kind == "weather":
            self.busy = True
            self.state("thinking")
            self.job(lambda: WeatherService(config.OPENWEATHER_API_KEY).get_weather_report(config.DEFAULT_CITY), self.reply)

    def toggle_telegram(self):
        if self.telegram:
            self.telegram.stop()
            return
        try:
            worker = TelegramWorker(
                config.TELEGRAM_BOT_TOKEN,
                config.TELEGRAM_ALLOWED_USER_IDS,
                config.TELEGRAM_WHISPER_MODEL,
                config.TELEGRAM_VOICE_LANGUAGE,
                self,
            )
            self.telegram = worker
            worker.status.connect(self.message)
            worker.task.connect(self.remote)
            worker.finished.connect(self.telegram_finished)
            worker.start()
            self.emit({"type": "telegram_state", "connected": True})
        except ValueError as exc:
            self.message(str(exc))
            self.emit({"type": "telegram_state", "connected": False})

    def telegram_finished(self):
        worker, self.telegram = self.telegram, None
        worker.deleteLater()
        self.emit({"type": "telegram_state", "connected": False})
        self.message("Telegram: off")
        if self.closing:
            self.shutdown()

    def remote(self, task):
        remote_owner = f"telegram:{getattr(task, 'user_id', '')}"
        if (
            self.live_active
            or (self.live_session and self.live_session.is_active)
            or self.safety.current_owner == "live"
        ):
            task.finish("FLUX Live Mode currently owns desktop input. Stop Live Mode before running remote commands.")
        elif (
            self.closing
            or self.busy
            or self.paused
            or self.safety.has_conflicting_owner(remote_owner)
            or task.cancelled.is_set()
            or not self.telegram
            or self.telegram.stopped.is_set()
        ):
            task.finish("FLUX is paused, busy, or disconnected. Please try again later.")
        elif task.kind == "screenshot":
            try:
                task.finish(capture_primary_screen())
            except RuntimeError as exc:
                task.finish(str(exc))
        else:
            self.message(f"Telegram: {task.text}", "user")
            tg_src = "telegram_voice" if getattr(task, "kind", "") == "voice" else "telegram_text"
            self.command(task.text, task, source=tg_src)

    def _current_config_payload(self):
        return {
            "visionProvider": config.VISION_PROVIDER,
            "nvidiaApiKey": config.NVIDIA_API_KEY,
            "nvidiaModel": config.NVIDIA_MODEL,
            "geminiApiKey": config.GEMINI_API_KEY,
            "geminiModel": config.GEMINI_MODEL,
            "geminiLiveModel": config.GEMINI_LIVE_MODEL,
            "groqApiKey": config.GROQ_API_KEY,
            "groqModel": config.GROQ_MODEL,
            "whisperModel": config.WHISPER_MODEL,
            "whisperLanguage": config.WHISPER_LANGUAGE,
            "openweatherApiKey": config.OPENWEATHER_API_KEY,
            "defaultCity": config.DEFAULT_CITY,
            "mouseTakeoverGuard": bool(config.FLUX_MOUSE_TAKEOVER_GUARD),
            "confirmSensitive": bool(config.FLUX_CONFIRM_SENSITIVE),
            "nvidiaConfigured": bool(config.NVIDIA_API_KEY),
            "geminiConfigured": bool(config.GEMINI_API_KEY),
            "groqConfigured": bool(config.GROQ_API_KEY),
        }

    def _save_config_values(self, values):
        key_map = {
            "visionProvider": "VISION_PROVIDER",
            "nvidiaApiKey": "NVIDIA_API_KEY",
            "nvidiaModel": "NVIDIA_MODEL",
            "geminiApiKey": "GEMINI_API_KEY",
            "geminiModel": "GEMINI_MODEL",
            "geminiLiveModel": "GEMINI_LIVE_MODEL",
            "groqApiKey": "GROQ_API_KEY",
            "groqModel": "GROQ_MODEL",
            "whisperModel": "WHISPER_MODEL",
            "whisperLanguage": "WHISPER_LANGUAGE",
            "openweatherApiKey": "OPENWEATHER_API_KEY",
            "defaultCity": "DEFAULT_CITY",
            "mouseTakeoverGuard": "FLUX_MOUSE_TAKEOVER_GUARD",
            "confirmSensitive": "FLUX_CONFIRM_SENSITIVE",
        }
        bool_env_keys = {"FLUX_MOUSE_TAKEOVER_GUARD", "FLUX_CONFIRM_SENSITIVE"}
        updates = {}
        for field, env_key in key_map.items():
            if field not in values:
                continue
            raw = values[field]
            if env_key in bool_env_keys:
                updates[env_key] = "true" if bool(raw) else "false"
            else:
                val = str(raw).strip()
                if env_key == "VISION_PROVIDER":
                    val = val.lower() if val.lower() in {"auto", "nvidia", "gemini"} else "auto"
                elif env_key == "NVIDIA_MODEL" and not val:
                    val = "nvidia/nemotron-3.5-super-vl-120b-a12b"
                elif env_key == "GEMINI_MODEL" and not val:
                    val = "gemini-3.1-flash-lite"
                elif env_key == "GEMINI_LIVE_MODEL" and not val:
                    val = "gemini-3.8-live"
                elif env_key == "GROQ_MODEL" and not val:
                    val = "llama-3.3-70b-versatile"
                elif env_key == "WHISPER_MODEL" and not val:
                    val = "whisper-large-v3"
                elif env_key == "DEFAULT_CITY" and not val:
                    val = "Nagpur"
                updates[env_key] = val

        if not updates:
            self.emit({"type": "config_saved", "ok": False, "message": "No settings provided."})
            return

        env_path = Path(__file__).resolve().parents[1] / ".env"
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", prefix=".env.", suffix=".tmp",
                dir=env_path.parent, delete=False,
            ) as handle:
                temporary = Path(handle.name)
                if env_path.is_file():
                    handle.write(env_path.read_text(encoding="utf-8"))
            for env_key, val in updates.items():
                set_key(str(temporary), env_key, val, quote_mode="always")
            os.replace(temporary, env_path)
        except Exception as exc:
            self.emit({"type": "config_saved", "ok": False, "message": f"Failed to write .env: {exc}"})
            return
        finally:
            if temporary and temporary.exists():
                temporary.unlink()

        for env_key, val in updates.items():
            setattr(config, env_key, val == "true" if env_key in bool_env_keys else val)
        self.reload()
        self.emit({"type": "config_data", "config": self._current_config_payload()})
        self.emit({"type": "config_saved", "ok": True, "message": "API keys saved and activated."})
        self.message("API keys saved and activated.", "system")

    def _fetch_nvidia_models(self, api_key):
        from backend.ai import list_nvidia_models
        return list_nvidia_models(api_key, endpoint=config.NVIDIA_API_URL, vision_only=True)

    def _run_keys_test(self):
        from backend.ai import NvidiaChatService, list_nvidia_models

        results = {}
        # Test NVIDIA NIM
        if config.NVIDIA_API_KEY:
            reply = NvidiaChatService(
                api_key=config.NVIDIA_API_KEY,
                model=config.NVIDIA_MODEL,
                endpoint=config.NVIDIA_API_URL,
            ).ask("Say hi in one word.", system_prompt="Reply briefly.", max_tokens=256)
            if not is_ai_error(reply):
                results["nvidia"] = "OK"
            else:
                if "410" in reply or "404" in reply:
                    live = list_nvidia_models(config.NVIDIA_API_KEY, endpoint=config.NVIDIA_API_URL, vision_only=True)
                    if live:
                        results["nvidia"] = f"Model retired — try: {', '.join(live[:3])}"
                    else:
                        results["nvidia"] = reply[:140]
                else:
                    results["nvidia"] = reply[:140]
        else:
            results["nvidia"] = "Not set"

        # Test Gemini
        if config.GEMINI_API_KEY:
            try:
                from google import genai
                client = genai.Client(api_key=config.GEMINI_API_KEY)
                resp = client.models.generate_content(
                    model=config.GEMINI_MODEL,
                    contents="Reply with OK",
                )
                txt = (getattr(resp, "text", None) or "").strip()
                results["gemini"] = "OK" if txt else "Empty response"
            except Exception as exc:
                results["gemini"] = str(exc)[:140]
        else:
            results["gemini"] = "Not set"

        # Test Groq
        if config.GROQ_API_KEY:
            reply = GroqService(api_key=config.GROQ_API_KEY, model=config.GROQ_MODEL).ask(
                "Reply with OK", system_prompt="Reply only OK."
            )
            results["groq"] = "OK" if not is_ai_error(reply) else reply[:140]
        else:
            results["groq"] = "Not set"
        return results

    def _finish_keys_test(self, result, error):
        self.busy = False
        if error or not isinstance(result, dict):
            trace("AI", "keys_test", f"API keys test failed: {error or 'Test failed'}", level="error")
            self.state("paused" if self.paused else "idle")
            self.emit({"type": "keys_test_result", "ok": False, "detail": str(error or "Test failed")})
            return
        n_ok = result.get("nvidia") == "OK"
        g_ok = result.get("gemini") == "OK"
        q_ok = result.get("groq") == "OK"
        summary = f"NVIDIA: {result.get('nvidia')}\nGemini: {result.get('gemini')}\nGroq: {result.get('groq')}"
        trace(
            "AI",
            "keys_test",
            f"API keys test | NVIDIA={result.get('nvidia')} | Gemini={result.get('gemini')} | Groq={result.get('groq')}",
            level="ok" if (n_ok or g_ok or q_ok) else "warn",
            meta={"nvidia_ok": n_ok, "gemini_ok": g_ok, "groq_ok": q_ok},
        )
        self.state("paused" if self.paused else "idle")
        self.emit({
            "type": "keys_test_result",
            "ok": n_ok or g_ok or q_ok,
            "nvidia": result.get("nvidia", ""),
            "gemini": result.get("gemini", ""),
            "groq": result.get("groq", ""),
            "detail": summary,
        })

    def shutdown(self):
        self.wake_listener.stop()
        if self.live_session is not None or self.live_active:
            self.stop_live(emit_message=False)
        if self.telegram:
            self.telegram.stop()
        if self.jobs or self.telegram:
            return
        app = QApplication.instance()
        if app is not None:
            app.quit()


def main():
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
    output = sys.stdout
    sys.stdout = sys.stderr  # third-party logs cannot corrupt the protocol

    def emit(event):
        output.write(json.dumps(event, ensure_ascii=True) + "\n")
        output.flush()

    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    runtime = Runtime(emit)

    def read():
        for line in sys.stdin:
            try:
                runtime.incoming.emit(json.loads(line))
            except ValueError:
                continue
        runtime.incoming.emit({"type": "shutdown"})

    threading.Thread(target=read, daemon=True).start()
    return app.exec_()


if __name__ == "__main__":
    raise SystemExit(main())
