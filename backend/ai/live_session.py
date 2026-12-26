"""Phase 4 Gemini Live API bidirectional audio + screen video + non-blocking OS tool session."""

import asyncio
import base64
from copy import copy
from itertools import count
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Set

import numpy as np

from backend import config
from backend.ai.outcomes import ActionOutcome, link_feedback
from backend.browser_engine.browser_actions import BROWSER_RULE
from backend.os_control.settings import SETTING_RULE
from backend.personality import LIVE_STYLE
from backend.os_control import (
    AbortRequested,
    GROUNDED_TOOL_DECLARATIONS,
    OSExecutor,
    SafetyGuard,
    ScreenCapture,
    TOOL_DECLARATIONS,
)
from backend.os_control.grounding import ScreenGrounder
from backend.os_control.ocr_grounder import WindowsOcrGrounder
from backend.os_control.intent import (
    ambiguous_input_question,
    check_click,
    click_label,
    is_check_request,
    is_confirmation_reply,
    matches_label,
    risky_action_confirmation_needed,
)
from backend.os_control.observation import ObservationError, observe
from backend.os_control.ui_automation import TARGET_SCAN_SECONDS
from backend.os_control.screen import region_diff
from backend.telemetry import trace, trace_attempt


_COORDINATE_CLICKS = {"click", "double_click", "right_click"}
_CLICK_TOOLS = _COORDINATE_CLICKS | {"click_element", "click_id", "type_into_id", "scroll_until_visible"}
_VISUAL_MUTATION_TOOLS = {
    "browser_control",
    "setting_control",
    "click_id",
    "type_into_id",
    "scroll_until_visible",
    "drag",
    "click",
    "double_click",
    "right_click",
    "click_element",
    "set_slider",
    "type_text",
    "press_key",
    "hotkey",
    "scroll",
    "open_app",
    "open_url",
    "focus_window",
    "maximize_window",
}


LIVE_SYSTEM_PROMPT_TEMPLATE = LIVE_STYLE + BROWSER_RULE + SETTING_RULE + """
Use list_windows to distinguish minimized, restored and maximized windows. Focus minimized apps. If the visible target window is too small to expose controls, call maximize_window with its exact title and inspect the new layout before clicking. Resolve the user's intended application before acting. FLUX chat is not the task target. Use list_windows and focus_window, then inspect a fresh frame. Scroll requires the exact target_window title and coordinates inside its intended content pane, not the toolbar or navigation sidebar. On a pointer_target rejection (especially if the FLUX HUD covers those coordinates), NEVER repeat the same coordinates — immediately pick an unobstructed spot outside the reported HUD box or use a keyboard shortcut (e.g. `press_key("space")` / `press_key("k")` to pause/play video, `press_key("m")` to mute, `press_key("escape")` to close a video/modal).
You continuously see live frames of the user's primary Windows desktop and hear the user in real time.

CORE RULES:
1. LANGUAGE & NOISE HANDLING: The user speaks English, Hindi, or Hinglish. Reply concisely in the user's language. Keep the established language through short unclear interjections. If the target is unclear ask before acting. For named clicks, inspect the label before choosing a badge. A sender or item name can be one field in a longer row. Never substitute a nearby action.
2. COORDINATE GRID & PRECISION: Every video frame has a normalized 0..1000 coordinate grid drawn along the edges (`100` to `900`), where (0, 0) is top-left and (1000, 1000) is bottom-right. Use the edge grid ticks and lines to pinpoint exact (x, y) centers whenever clicking by coordinates.
3. DUAL MODE (ACTION vs. VISUAL GUIDANCE):
   - MULTI-STEP TASKS: Work toward the requested end state one transition at a time. After each click inspect the fresh frame and visible_controls, starting with new_control_ids. Check the active dialog, required fields and validation errors before choosing the next action. A delivered click or a changed screen does not prove success. If loading, wait and inspect again. Never resubmit blindly. For account creation distinguish registration from signing in with an existing account, use only user-authorized details, and report completion only with visible confirmation. Pause for missing details or user-only verification.
   - PAGEMAP REGIONS & HIDDEN TARGETS: Inspect region headers (`[MODAL / DIALOG]`, `[BROWSER CHROME]`, `[NAVIGATION / SIDEBAR]`, `[HEADER]`, `[MAIN CONTENT]`) in `visible_controls` so you never confuse browser chrome with page navigation or static headings (`[STATIC TEXT / CONTEXT]`) with clickable links. If a requested item is not visible, check for a collapsed menu (`expanded=false`), scroll the right region, or use `Ctrl+F` instead of guessing blind clicks.
   - NUMBERED CONTROLS: Use click_id on the latest matching badge, never its coordinates. Old ids expire. Inspect fresh visible_controls after scrolling. Use type_into_id only for a verified input. For a named item prefer the matching full title link. If status is needs_user, stop trying tools and ask which name the user meant.
   - CHECKBOXES & SLIDERS: Inspect state first. Only toggle checkboxes if needed and confirm observed_state. For ANY Slider (e.g. Brightness, Volume), ALWAYS use `set_slider(element, value)` — NEVER use `click` or `click_id` on a slider. Only claim success when `verified=true` (and `actual` matches `requested`).
   - ACTION MODE: When the user asks you to perform a task on the PC, prefer `click_element(query)` or `find_ui_elements(query)` FIRST whenever clicking a named button, search box, tab, link, or input field in ANY app (Chrome, YouTube, WhatsApp, Spotify, VS Code, Notepad, Settings) instead of guessing raw (x, y) coordinates. Fall back to grid-guided `click(x, y)` only if UI Automation does not list the target (e.g., canvas, video player, or custom icon).
   - Use `open_app`, `open_url`, `focus_window`, and universal shortcuts whenever faster and more reliable: on YouTube press `/` (`press_key("/")`) to focus the search bar instantly; in browsers use `Ctrl+L` (`hotkey(["ctrl", "l"])`) for the address bar and `Ctrl+F` (`hotkey(["ctrl", "f"])`) to find text on the page.
   - NEVER call `open_app` twice for the same app: after calling `open_app`, wait briefly or call `list_windows`/`focus_window` instead of launching a second duplicate window.
   - CLOSING APPS & SAVE DIALOGS: After pressing `Alt+F4` (`hotkey(["alt", "f4"])`), if a Save / Don't save / Cancel dialog appears (check `visible_buttons` or the screen), DO NOT keep pressing `Alt+F4` or switching windows. Either click the exact button label (`click_element("Don't save")` / `click_element("Save")`) if the user already told you, or ask the user briefly whether to Save or Don't save.
   - POPUP / ONE-TAP GUARD: If a floating popup (like Google "Continue as ..." or a notification bubble) appears over a page when the user asked to click a specific button (e.g. "Log in"), click the EXACT button the user requested — do NOT click a different popup button unless the user asks for it, and NEVER say "logged in" until you visually confirm the logged-in page.
   - Do NOT call `wait(5)` unnecessarily; only call `wait(1)` or `wait(2)` if the screen is visibly blank or loading.
   - INPUT: On a focus or protected-field error, stop dependent input. Re-identify the field. Never simulate typing via other keys to bypass a refusal.
   - HONEST VERIFICATION: A delivered tool with goal_status unknown or `verified=false` requires independent confirmation — NEVER claim an action succeeded or repeat a requested value unless `verified=true` / `effect_verified=true`. For any "check" or verification request ("check karo", "is it set?"), ALWAYS perform a fresh read (`find_ui_elements` or `windows_settings` read) first; NEVER answer from memory of an earlier turn. `screen_changed` and `diff_score` are coarse hints, not proof of success or failure: animation may change the screen and small changes can be missed. If uncertain, inspect with `find_ui_elements` and recover or ask the user rather than claiming success.
   - GUIDANCE MODE (Skydive Visual Pointer): When the user asks WHERE something is, HOW to do something, or asks you to guide/show them WITHOUT clicking, call `highlight_screen(x, y, label, width, height, duration)` to draw a glowing spotlight box and callout label on their screen without moving the mouse or clicking. Call `clear_highlights()` before highlighting a new step or when guidance is complete.
4. HARD SAFETY:
   - {safety_rule}
   - NEVER enter passwords, OTPs, banking PINs, or payment card details autonomously.
   - NEVER click empty corners like (0, 0) or type replies into the FLUX HUD itself — your spoken voice and transcript already reach the user automatically."""

LIVE_SYSTEM_INSTRUCTION = LIVE_SYSTEM_PROMPT_TEMPLATE


def _level_live_audio(chunk):
    """Raise quiet voice after echo rejection, preserving silence and headroom."""
    pcm = np.frombuffer(chunk, dtype="<i2").astype(np.float32)
    if not pcm.size:
        return chunk
    rms = float(np.sqrt(np.mean(pcm * pcm)))
    if not 40 <= rms < 900:
        return chunk
    gain = min(4.0, 900 / rms, 30000 / float(np.abs(pcm).max()))
    return (pcm * gain).astype("<i2").tobytes() if gain > 1 else chunk


def _resample_pcm16(samples: np.ndarray, src_rate: int, dst_rate: int = 16000) -> bytes:
    """Resample 1D int16 mono PCM samples to little-endian int16 bytes at dst_rate."""
    mono = np.asarray(samples).reshape(-1)
    if mono.size == 0:
        return b""
    if src_rate <= 0 or src_rate == dst_rate:
        return mono.astype("<i2", copy=False).tobytes()
    output_count = max(1, int(round(mono.size * float(dst_rate) / float(src_rate))))
    src_positions = np.arange(mono.size, dtype=np.float64) / float(src_rate)
    dst_positions = np.arange(output_count, dtype=np.float64) / float(dst_rate)
    resampled = np.interp(dst_positions, src_positions, mono.astype(np.float64))
    return np.clip(np.round(resampled), -32768, 32767).astype("<i2").tobytes()


def _put_drop_oldest(queue: asyncio.Queue, item: Any) -> None:
    """Enqueue an item without blocking; drop the oldest entry if the queue is full."""
    if queue.full():
        try:
            queue.get_nowait()
        except asyncio.QueueEmpty:
            pass
    try:
        queue.put_nowait(item)
    except asyncio.QueueFull:
        pass


class GeminiLiveSession:
    """Manages a live Gemini WebSocket session in a dedicated daemon thread with asyncio."""

    INPUT_SAMPLE_RATE = 16000
    OUTPUT_SAMPLE_RATE = 24000
    INPUT_CHANNELS = 1
    OUTPUT_CHANNELS = 1
    VIDEO_FPS = 1.0
    VIDEO_KEEPALIVE_SEC = 4.0
    MAX_PLAYBACK_BUFFER_BYTES = OUTPUT_SAMPLE_RATE * 2 * 10  # 10s of 24kHz mono PCM16
    _VISUAL_MUTATION_TOOLS = _VISUAL_MUTATION_TOOLS
    _SPEAKER_ECHO_RMS_THRESHOLD = 0.032
    _IDLE_NOISE_RMS_THRESHOLD = 0.0012
    _SPEAKER_ECHO_TAIL_SEC = 0.45
    _POST_ACTION_SETTLE_APP_SEC = 0.75
    _POST_ACTION_SETTLE_INPUT_SEC = 0.22

    def __init__(
        self,
        os_executor: OSExecutor,
        safety: SafetyGuard,
        *,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        screen: Optional[ScreenCapture] = None,
        on_transcript: Optional[Callable[[str, str], None]] = None,
        on_state: Optional[Callable[[bool, bool], None]] = None,
        on_step: Optional[Callable[[str], None]] = None,
        on_error: Optional[Callable[[str], None]] = None,
        client_factory: Optional[Callable[[str], Any]] = None,
        audio_enabled: bool = True,
        video_enabled: bool = True,
        video_interval: float = 1.0,
        video_keepalive: float = 4.0,
    ):
        self.safety = safety
        self.api_key = api_key if api_key is not None else config.GEMINI_API_KEY
        self.model = model or config.GEMINI_LIVE_MODEL
        self.screen = screen or ScreenCapture(
            max_edge=1280,
            jpeg_quality=78,
            diff_threshold=2.2,
        )
        self.os_executor = os_executor.for_screen(self.screen)
        self._grounder = ScreenGrounder(self.os_executor.ui_inspector, max_elements=80, timeout_s=0.55,
                                         browser_bridge=self.os_executor.browser.bridge)
        self._ids = count(1)
        self._target_query = ""
        self._requested_label = ""
        self._spoken_context = ""
        self._label_misses = 0
        self._user_turn = 0
        self._turn_user_text = ""
        self._turn_read_performed = False
        self._pending_confirmation = None
        self._confirmed_risky = None
        self._target_until = 0.0
        self._last_gray = None
        self._rejected_points = []
        self._last_left_click = None
        self._failed_targets = {}
        self._action_succeeded_since_failure = False
        self.on_transcript = on_transcript
        self.on_state = on_state
        self.on_step = on_step
        self.on_error = on_error
        self._client_factory = client_factory
        self.audio_enabled = bool(audio_enabled)
        self.video_enabled = bool(video_enabled)
        self.video_interval = max(0.05, float(video_interval))
        self.video_keepalive = max(0.2, float(video_keepalive))

        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._session: Any = None
        self._stop_event = threading.Event()
        self._ready_event = threading.Event()
        self._async_stop: Optional[asyncio.Event] = None
        self._send_lock: Optional[asyncio.Lock] = None
        self._tool_lock: Optional[asyncio.Lock] = None
        self._capture_lock: Optional[asyncio.Lock] = None
        self._active = False
        self._muted = False
        self._sent_mute_end = False

        self._speaker_queue: Optional[asyncio.Queue] = None
        self._mic_queue: Optional[asyncio.Queue] = None
        self._playback_lock = threading.Lock()
        self._playback_buffer = bytearray()
        self._pending_texts: List[str] = []

        self._input_transcript_buf: List[str] = []
        self._output_transcript_buf: List[str] = []
        self._cancelled_tool_ids: Set[str] = set()
        self._tool_tasks: Set[asyncio.Task] = set()
        self._interruption_count = 0
        self._video_frames_sent = 0
        self._audio_chunks_in = 0
        self._audio_chunks_out = 0
        self._last_frame_ts: float = 0.0
        self._speaker_active_until: float = 0.0
        self._visual_action_in_progress: bool = False
        self._echo_chunks_suppressed: int = 0

    @property
    def is_active(self) -> bool:
        with self._lock:
            return self._active

    @property
    def is_muted(self) -> bool:
        with self._lock:
            return self._muted

    @property
    def speaker_queue(self) -> Optional[asyncio.Queue]:
        return self._speaker_queue

    def wait_until_ready(self, timeout: float = 5.0) -> bool:
        """Wait for the live session WebSocket connection to become ready."""
        return self._ready_event.wait(timeout)

    def _emit_transcript(self, role: str, text: str) -> None:
        cleaned = str(text or "").strip()
        if cleaned and self.on_transcript:
            try:
                self.on_transcript(role, cleaned)
            except Exception:
                pass

    def _emit_state(self, active: bool, muted: bool) -> None:
        if self.on_state:
            try:
                self.on_state(bool(active), bool(muted))
            except Exception:
                pass

    def _emit_step(self, text: str) -> None:
        cleaned = str(text or "").strip()
        if cleaned and self.on_step:
            try:
                self.on_step(cleaned)
            except Exception:
                pass

    def _emit_error(self, text: str) -> None:
        cleaned = str(text or "").strip()
        if cleaned and self.on_error:
            try:
                self.on_error(cleaned)
            except Exception:
                pass

    def _build_system_instruction(self) -> str:
        if self.safety.confirm_sensitive:
            rule = (
                "Before clicking final Send on a message/email, deleting files, submitting a payment/order, "
                "or changing a sensitive_confirm Windows setting (Wi-Fi/Bluetooth/Airplane/Proxy/VPN/privacy/startup/"
                "clipboard/explorer flags/restart updates), pause and ask the user verbally for brief confirmation "
                "unless they already explicitly confirmed."
            )
        else:
            rule = (
                "Sensitive confirmation is OFF; you may complete messaging and sensitive preference tasks directly, "
                "but still never enter passwords, OTPs, PINs, or payment details."
            )
        return LIVE_SYSTEM_PROMPT_TEMPLATE.format(safety_rule=rule)

    def _build_tools(self) -> List[Any]:
        from google.genai import types

        declarations = [
            types.FunctionDeclaration(
                name=item["name"],
                description=item["description"],
                parameters_json_schema=item["parameters"],
                behavior=types.Behavior.NON_BLOCKING,
            )
            for item in GROUNDED_TOOL_DECLARATIONS
        ]
        return [types.Tool(function_declarations=declarations)]

    def _build_live_config(self) -> Any:
        from google.genai import types

        return types.LiveConnectConfig(
            response_modalities=[types.Modality.AUDIO],
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            context_window_compression=types.ContextWindowCompressionConfig(
                sliding_window=types.SlidingWindow()
            ),
            tools=self._build_tools(),
            system_instruction=types.Content(
                parts=[types.Part(text=self._build_system_instruction())]
            ),
        )

    def _get_client(self) -> Any:
        if self._client_factory is not None:
            return self._client_factory(self.api_key)
        from google import genai

        return genai.Client(api_key=self.api_key)

    def start(self) -> bool:
        """Start the Gemini Live session in a dedicated daemon thread (non-blocking)."""
        with self._lock:
            if self._active and self._thread and self._thread.is_alive():
                return True
            if not self.api_key and self._client_factory is None:
                missing_key = True
            else:
                missing_key = False
                self._stop_event.clear()
                self._ready_event.clear()
                self._active = True
                self._muted = False
                self._sent_mute_end = False
                self._pending_texts.clear()
                self._last_gray = None
                self._rejected_points.clear()
                self._last_left_click = None
                self._failed_targets.clear()
                self._requested_label = self._target_query = ""
                self._spoken_context = ""
                self._label_misses = 0
                self.os_executor.reset_click_history()
                self._user_turn = 0
                if self.video_enabled:
                    self.os_executor.invalidate_observation()
                else:
                    # No initial stream frame is expected in tool-only sessions.
                    self.os_executor.set_grounding(None)
                    self.os_executor.reset_input_binding()
                self._input_transcript_buf.clear()
                self._output_transcript_buf.clear()
                self._cancelled_tool_ids.clear()
                self._interruption_count = 0
                self._video_frames_sent = 0
                self._audio_chunks_in = 0
                self._audio_chunks_out = 0
                self._last_frame_ts = 0.0
                self._speaker_active_until = 0.0
                self._visual_action_in_progress = False
                self._echo_chunks_suppressed = 0
                with self._playback_lock:
                    self._playback_buffer.clear()
                self._thread = threading.Thread(
                    target=self._thread_main,
                    name="flux-gemini-live",
                    daemon=True,
                )
                thread = self._thread

        if missing_key:
            trace(
                "LIVE",
                "disconnected",
                "Cannot start Live Mode: GEMINI_API_KEY is not configured.",
                level="error",
                meta={"model": self.model},
            )
            self._emit_error("Gemini API key is not configured. Open API Keys and enter GEMINI_API_KEY.")
            self._emit_state(False, False)
            return False

        self._emit_state(True, False)
        thread.start()
        return True

    def stop(self, timeout: float = 3.0) -> None:
        """Stop the live session cleanly, flush speaker audio immediately, and join the thread."""
        with self._lock:
            was_active = self._active
            self._stop_event.set()
            self._active = False
            self._muted = False
            self._speaker_active_until = 0.0
            self._pending_texts.clear()
            loop = self._loop
            async_stop = self._async_stop
            thread = self._thread

        self._clear_speaker_queue()

        if loop is not None and not loop.is_closed():
            def _signal_stop() -> None:
                self._drain_speaker_queue_nowait()
                if async_stop is not None:
                    async_stop.set()
                for task in list(self._tool_tasks):
                    task.cancel()

            try:
                loop.call_soon_threadsafe(_signal_stop)
            except RuntimeError:
                pass

        if thread is not None and thread.is_alive() and threading.current_thread() is not thread:
            thread.join(timeout=max(0.1, float(timeout)))

        with self._lock:
            if self._thread is thread and (thread is None or not thread.is_alive()):
                self._thread = None

        if was_active:
            self._emit_state(False, False)

    def set_muted(self, muted: bool) -> None:
        """Mute or unmute microphone audio streaming. Sends audio_stream_end=True once on mute."""
        target = bool(muted)
        should_send_end = False
        with self._lock:
            prev = self._muted
            self._muted = target
            active = self._active
            loop = self._loop
            session = self._session
            if target and not prev and active and not self._sent_mute_end:
                self._sent_mute_end = True
                should_send_end = True
            elif not target:
                self._sent_mute_end = False

        if should_send_end and loop is not None and not loop.is_closed() and session is not None:
            try:
                asyncio.run_coroutine_threadsafe(self._send_audio_stream_end(session), loop)
            except RuntimeError:
                pass

        if active and prev != target:
            trace(
                "LIVE",
                "muted" if target else "unmuted",
                f"Live microphone {'muted' if target else 'unmuted'}",
                level="info",
                meta={"muted": target},
            )
        self._emit_state(active, target if active else False)

    def send_text(self, text: str) -> bool:
        """Send a real-time user text message into the active Gemini Live session."""
        cleaned = str(text or "").strip()
        if not cleaned:
            return False
        with self._lock:
            if not self._active or self._stop_event.is_set():
                return False
            loop = self._loop
            session = self._session
            if loop is None or loop.is_closed() or session is None:
                self._pending_texts.append(cleaned)
                return True

        try:
            asyncio.run_coroutine_threadsafe(self._send_text_async(session, cleaned), loop)
            return True
        except RuntimeError:
            return False

    def _drain_speaker_queue_nowait(self) -> None:
        queue = self._speaker_queue
        if queue is None:
            return
        while True:
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                break

    @staticmethod
    def _pcm16_rms(pcm_bytes: bytes) -> float:
        """Compute normalized RMS amplitude [0.0..1.0] for little-endian int16 PCM bytes."""
        if not pcm_bytes:
            return 0.0
        even_len = len(pcm_bytes) - (len(pcm_bytes) % 2)
        if even_len <= 0:
            return 0.0
        samples = np.frombuffer(pcm_bytes[:even_len], dtype="<i2").astype(np.float32) / 32768.0
        if samples.size == 0:
            return 0.0
        return float(np.sqrt(np.mean(np.square(samples))))

    def _mark_speaker_active(self, now: Optional[float] = None) -> None:
        ts = time.monotonic() if now is None else float(now)
        target = ts + self._SPEAKER_ECHO_TAIL_SEC
        if target > self._speaker_active_until:
            self._speaker_active_until = target

    def _should_send_mic_chunk(self, pcm_bytes: bytes, now: Optional[float] = None) -> bool:
        """Echo-guard: suppress low-RMS mic frames while speaker audio is active, allowing loud barge-in.

        When the speaker is silent (now >= _speaker_active_until), always send audio normally so
        Gemini Live's server-side VAD receives quiet trailing frames to detect end-of-turn cleanly.
        """
        if not pcm_bytes:
            return False
        ts = time.monotonic() if now is None else float(now)
        if ts < self._speaker_active_until:
            return self._pcm16_rms(pcm_bytes) >= self._SPEAKER_ECHO_RMS_THRESHOLD
        return True

    def _clear_speaker_queue(self) -> None:
        """Immediately flush both the playback buffer and async speaker queue."""
        self._speaker_active_until = 0.0
        with self._playback_lock:
            self._playback_buffer.clear()

        loop = self._loop
        if loop is None or loop.is_closed():
            self._drain_speaker_queue_nowait()
            return

        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None

        if running is loop:
            self._drain_speaker_queue_nowait()
        else:
            try:
                loop.call_soon_threadsafe(self._drain_speaker_queue_nowait)
            except RuntimeError:
                self._drain_speaker_queue_nowait()

    def _enqueue_speaker_audio(self, raw_data: Any) -> None:
        if self._speaker_queue is None:
            return
        if isinstance(raw_data, (bytes, bytearray, memoryview)):
            chunk = bytes(raw_data)
        elif isinstance(raw_data, str):
            try:
                chunk = base64.b64decode(raw_data)
            except Exception:
                return
        else:
            return
        if chunk:
            self._mark_speaker_active()
            _put_drop_oldest(self._speaker_queue, chunk)
            self._audio_chunks_out += 1
            if self._audio_chunks_out == 1 or self._audio_chunks_out % 15 == 0:
                trace(
                    "LIVE",
                    "audio_out",
                    f"Speaker audio chunk #{self._audio_chunks_out} queued ({len(chunk)} B)",
                    level="info",
                    meta={"chunks_out": self._audio_chunks_out, "bytes": len(chunk)},
                )

    def _begin_request(self, text):
        self._user_turn += 1
        self.os_executor.reset_click_history()
        self._label_misses = 0
        self._turn_user_text = str(text or "").strip()
        self._turn_read_performed = False
        if self._pending_confirmation is not None and is_confirmation_reply(self._turn_user_text):
            self._confirmed_risky = self._pending_confirmation
            self._pending_confirmation = None
        else:
            self._confirmed_risky = None
            self._pending_confirmation = None
        self._requested_label = click_label(text)
        self._target_query = self._requested_label
        self._target_until = time.monotonic() + 15

    def _flush_input_transcript(self) -> None:
        if not self._input_transcript_buf:
            return
        text = "".join(self._input_transcript_buf).strip()
        self._input_transcript_buf.clear()
        if text:
            self._begin_request(text)
            trace(
                "LIVE",
                "transcript_user",
                f'User: "{text}"',
                level="ok",
                meta={"transcript": text},
            )
            self._emit_transcript("user", text)

    def _flush_output_transcript(self) -> None:
        if not self._output_transcript_buf:
            return
        text = "".join(self._output_transcript_buf).strip()
        self._output_transcript_buf.clear()
        if text:
            self._spoken_context = text
            if is_check_request(self._turn_user_text) and not self._turn_read_performed:
                trace(
                    "LIVE",
                    "unverified_check_reply",
                    "Check request answered without a fresh tool read",
                    level="warn",
                    meta={"user_text": self._turn_user_text[:120]},
                )
            trace(
                "LIVE",
                "transcript_flux",
                f'FLUX: "{text}"',
                level="ok",
                meta={"transcript": text},
            )
            self._emit_transcript("flux", text)

    async def _send_realtime(self, session: Any, **kwargs: Any) -> None:
        if self._async_stop is not None and self._async_stop.is_set():
            return
        lock = self._send_lock
        if lock is not None:
            async with lock:
                await session.send_realtime_input(**kwargs)
        else:
            await session.send_realtime_input(**kwargs)

    async def _send_text_async(self, session: Any, text: str) -> None:
        try:
            self._begin_request(text)
            await self._send_realtime(session, text=text)
        except Exception as exc:
            if not self._stop_event.is_set():
                self._emit_error(f"Live text send failed: {exc}")

    async def _send_audio_stream_end(self, session: Any) -> None:
        try:
            await self._send_realtime(session, audio_stream_end=True)
        except Exception:
            pass

    async def _send_tool_response(self, session: Any, function_responses: List[Any]) -> None:
        if not function_responses:
            return
        lock = self._send_lock
        if lock is not None:
            async with lock:
                await session.send_tool_response(function_responses=function_responses)
        else:
            await session.send_tool_response(function_responses=function_responses)

    def _post_action_settle_delay(self, tool_name: str) -> float:
        if tool_name in {"open_app", "open_url"}:
            return self._POST_ACTION_SETTLE_APP_SEC
        if tool_name in _VISUAL_MUTATION_TOOLS:
            return self._POST_ACTION_SETTLE_INPUT_SEC
        return 0.0

    def _is_stopped_or_aborted(self) -> bool:
        if self._stop_event.is_set() or self.safety.is_aborted:
            return True
        if self._async_stop is not None and self._async_stop.is_set():
            return True
        return False

    async def _sleep_interruptible_async(self, seconds: float) -> bool:
        """Sleep up to `seconds`, waking early on stop or safety abort. Returns False if interrupted."""
        if seconds <= 0:
            return not self._is_stopped_or_aborted()
        deadline = time.monotonic() + float(seconds)
        while True:
            if self._is_stopped_or_aborted():
                return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return True
            step = min(0.05, remaining)
            if self._async_stop is not None:
                try:
                    await asyncio.wait_for(self._async_stop.wait(), timeout=step)
                    return False
                except asyncio.TimeoutError:
                    continue
            else:
                await asyncio.sleep(step)

    def _observe(self, recover_text=False):
        grounder = self._grounder
        query = self._target_query if time.monotonic() < self._target_until else ""
        if (query or recover_text) and grounder is not None:
            grounder = copy(grounder)
            grounder.timeout_s = max(grounder.timeout_s, TARGET_SCAN_SECONDS)
            if recover_text and getattr(grounder.inspector, "_element_provider", None) is None:
                grounder.ocr_grounder = WindowsOcrGrounder(timeout_s=2.0)
        return observe(self.os_executor, self.screen, grounder, goal=query,
                       force_ocr=recover_text, live_ids=self._ids)

    async def _settled_frame(self, recover_text=False):
        # Navigation can change the foreground mid-scan. Retry observation only,
        # never replay an action that might already have reached the desktop.
        for attempt in range(3):
            try:
                return await self._capture_screen_frame(recover_text)
            except ObservationError:
                if attempt == 2 or not await self._sleep_interruptible_async(0.15):
                    raise

    async def _capture_screen_frame(self, recover_text=False):
        if self._capture_lock is None:
            return await asyncio.to_thread(self._observe, recover_text)
        async with self._capture_lock:
            return await asyncio.to_thread(self._observe, recover_text)

    def _grounding_changed(self, prev, snap) -> bool:
        if prev is None or snap is None:
            return False
        if (prev.hwnd, prev.window_title, prev.current_url, prev.browser_stamp, prev.dialog_visible, prev.context) != (
                snap.hwnd, snap.window_title, snap.current_url, snap.browser_stamp, snap.dialog_visible, snap.context):
            return True
        sig = lambda s: tuple(
            (el.control_type, el.name, el.automation_id, el.dialog, el.enabled, el.state, el.value, el.x // 10, el.y // 10)
            for el in s.elements
        )
        return self._action_succeeded_since_failure and sig(prev) != sig(snap)

    async def _publish_frame(self, session, frame, snap):
        from google.genai import types

        await self._send_realtime(session, video=types.Blob(data=frame.jpeg_bytes, mime_type="image/jpeg"))
        self.screen.publish_reference(frame)
        if self._grounding_changed(self.os_executor.grounding, snap):
            self._failed_targets.clear()
            self._rejected_points.clear()
            self._action_succeeded_since_failure = False
        self.os_executor.set_grounding(snap)
        self._last_gray = frame.gray
        self._last_frame_ts = time.monotonic()
        self._video_frames_sent += 1

    def _attach_badges(self, elements):
        """Give the model executable ids only for exact, unique matches on its sent frame."""
        snap = self.os_executor.grounding
        if not snap or self.os_executor._grounding_dirty:
            return
        for item in elements:
            matches = [el.id for el in snap.elements if el.enabled and el.name == item.get("name")
                       and el.control_type == item.get("control_type")
                       and (not item.get("automation_id") or item["automation_id"] == el.automation_id)
                       and (not item.get("dialog") or item["dialog"] == el.dialog)
                       and el.x == item.get("x") and el.y == item.get("y")]
            if len(matches) == 1:
                item["click_id"] = matches[0]

    def _click_target(self, name, args):
        # Link retries across all click tools for the same control, never unrelated targets.
        snap = self.os_executor.grounding
        hwnd = getattr(snap, "hwnd", None)
        button = str(args.get("button", "left") or "left").strip().lower()
        count = str(2 if name == "double_click" else args.get("clicks", 1) or 1)
        if name == "right_click":
            button = "right"

        def _control_key(el, role_tag="click"):
            if role_tag == "click" and button == "left" and count == "1":
                return (hwnd, "control", el.control_type, el.name.strip().casefold(),
                        el.automation_id, el.dialog, el.x // 10, el.y // 10)
            return (hwnd, role_tag, button, count, el.control_type, el.name.strip().casefold(),
                    el.automation_id, el.dialog, el.x // 10, el.y // 10)

        if name in {"click_id", "type_into_id"}:
            el = snap.get(args.get("id")) if snap else None
            if el:
                return _control_key(el, "type_into_id" if name == "type_into_id" else "click")
            return (hwnd, name, button, count, str(args.get("id")))
        if name in {"click_element", "scroll_until_visible"}:
            if name == "scroll_until_visible" and not args.get("click"):
                return None
            query = str(args.get("query", "")).strip()
            if snap and query:
                matched = [el for el in snap.elements if el.enabled and matches_label(query, el.name)]
                if len(matched) == 1:
                    return _control_key(matched[0], "click")
            return (hwnd, "query", button, count, query.casefold())
        if name in _COORDINATE_CLICKS:
            try:
                nx, ny = float(args["x"]), float(args["y"])
            except (KeyError, TypeError, ValueError):
                return (hwnd, name, button, count, str(args.get("x")), str(args.get("y")))
            if snap:
                under = [
                    el for el in snap.elements
                    if el.enabled and abs(el.x - nx) <= el.width / 2.0 and abs(el.y - ny) <= el.height / 2.0
                ]
                for el in under:
                    ck = _control_key(el, "click")
                    if ck in self._failed_targets:
                        return ck
                if len(under) == 1:
                    return _control_key(under[0], "click")
            return (hwnd, "point", button, count, round(nx / 10), round(ny / 10))
        if name == "type_text":
            return (hwnd, name, self.os_executor._input_binding)
        return None

    def _repeat_delivered(self, name, args, hwnd):
        if not self._last_left_click or name != "click" or args.get("button", "left") != "left":
            return False
        stamp, window, x, y = self._last_left_click
        return (window == hwnd and time.monotonic() - stamp < 6
                and max(abs(x - float(args["x"])), abs(y - float(args["y"]))) <= 10)

    def _repeat_rejected(self, name, args):
        if name not in _COORDINATE_CLICKS:
            return False
        x, y = float(args["x"]), float(args["y"])
        hwnd = getattr(self.os_executor.grounding, "hwnd", None)
        for stamp, window, px, py, gray in self._rejected_points:
            if window != hwnd or time.monotonic() - stamp > 10 or max(abs(px-x), abs(py-y)) > 10:
                continue
            diff = region_diff(gray, self._last_gray, x, y, radius=18)
            if diff is None or diff < 4:
                return True
        return False

    async def _video_stream_loop(self, session: Any) -> None:
        """Stream ~1 FPS primary desktop JPEG frames on visual change or 4s keepalive."""
        if not self.video_enabled:
            return

        try:
            self.screen.reset_diff()
        except Exception:
            pass

        self._last_frame_ts = 0.0
        while self._async_stop is not None and not self._async_stop.is_set() and not self.safety.is_aborted:
            started = time.monotonic()
            if self._visual_action_in_progress:
                try:
                    await asyncio.wait_for(self._async_stop.wait(), timeout=0.05)
                    break
                except asyncio.TimeoutError:
                    continue
            try:
                # Do not replace the verifier's reference between motion and mouse-down.
                async with self._tool_lock:
                    frame, snap = await self._capture_screen_frame()
                    now = time.monotonic()
                    should_send = (
                        self._last_frame_ts == 0.0
                        or bool(frame.changed)
                        or getattr(self.os_executor.grounding, "elements", None) != snap.elements
                        or getattr(self.os_executor.grounding, "context", None) != snap.context
                        or (now - self._last_frame_ts) >= self.video_keepalive
                    )
                    if should_send and frame.jpeg_bytes and not self._async_stop.is_set():
                        await self._publish_frame(session, frame, snap)
                        kb = round(len(frame.jpeg_bytes) / 1024.0, 1)
                        if self._video_frames_sent == 1 or self._video_frames_sent % 5 == 0:
                            trace(
                                "LIVE",
                                "video_sent",
                                f"Screen frame #{self._video_frames_sent} sent ({kb} KB)",
                                level="info",
                                meta={
                                    "frames_sent": self._video_frames_sent,
                                    "kb": kb,
                                    "changed": bool(frame.changed),
                                },
                            )
            except asyncio.CancelledError:
                raise
            except Exception:
                # Keep live audio running even if one screen capture fails (e.g. UAC desktop).
                pass

            elapsed = time.monotonic() - started
            wait_for = max(0.02, self.video_interval - elapsed)
            try:
                await asyncio.wait_for(self._async_stop.wait(), timeout=wait_for)
                break
            except asyncio.TimeoutError:
                continue

    async def _mic_input_loop(self, session: Any) -> None:
        """Stream 16kHz 16-bit mono PCM microphone audio; send audio_stream_end=True once on mute."""
        if not self.audio_enabled:
            return

        from google.genai import types

        try:
            import sounddevice as sd
        except ImportError:
            trace("LIVE", "mic_error", "Live microphone requires sounddevice.", level="error")
            self._emit_error("Live microphone requires sounddevice.")
            return

        loop = asyncio.get_running_loop()
        mic_queue = self._mic_queue
        if mic_queue is None:
            return

        try:
            device = sd.default.device[0]
            if device is None or device < 0:
                raise RuntimeError("No default microphone input device found.")
            info = sd.query_devices(device, "input")
            if int(info.get("max_input_channels", 0)) < 1:
                raise RuntimeError("Default audio device has no microphone input.")
            device_name = str(info.get("name") or f"device #{device}")
            native_rate = int(info.get("default_samplerate") or self.INPUT_SAMPLE_RATE)
            blocksize = max(160, int(round(native_rate * 0.1)))
        except Exception as exc:
            trace("LIVE", "mic_error", f"Live microphone unavailable: {exc}", level="error")
            self._emit_error(f"Live microphone unavailable (text + vision still active): {exc}")
            return

        def _audio_callback(indata: np.ndarray, _frames: int, _time_info: Any, _status: Any) -> None:
            if self._stop_event.is_set() or self.is_muted:
                return
            pcm_bytes = _resample_pcm16(indata, native_rate, self.INPUT_SAMPLE_RATE)
            if pcm_bytes and not loop.is_closed():
                try:
                    loop.call_soon_threadsafe(_put_drop_oldest, mic_queue, pcm_bytes)
                except RuntimeError:
                    pass

        stream = None
        try:
            stream = sd.InputStream(
                samplerate=native_rate,
                device=device,
                channels=self.INPUT_CHANNELS,
                dtype="int16",
                blocksize=blocksize,
                callback=_audio_callback,
            )
            stream.start()
            trace(
                "LIVE",
                "mic_started",
                f"Live mic started: '{device_name}' @ {native_rate}Hz -> {self.INPUT_SAMPLE_RATE}Hz PCM",
                level="ok",
                meta={"device": device_name, "native_rate": native_rate, "rate": self.INPUT_SAMPLE_RATE},
            )
        except Exception as exc:
            trace("LIVE", "mic_error", f"Could not open microphone stream ({device_name}): {exc}", level="error")
            self._emit_error(f"Could not open microphone stream: {exc}")
            return

        was_streaming = False
        try:
            while self._async_stop is not None and not self._async_stop.is_set() and not self.safety.is_aborted:
                if self.is_muted:
                    while True:
                        try:
                            mic_queue.get_nowait()
                        except asyncio.QueueEmpty:
                            break
                    send_end = False
                    with self._lock:
                        if was_streaming and not self._sent_mute_end:
                            self._sent_mute_end = True
                            send_end = True
                    if send_end:
                        await self._send_audio_stream_end(session)
                    was_streaming = False
                    try:
                        await asyncio.wait_for(self._async_stop.wait(), timeout=0.05)
                        break
                    except asyncio.TimeoutError:
                        continue

                try:
                    chunk = await asyncio.wait_for(mic_queue.get(), timeout=0.1)
                except asyncio.TimeoutError:
                    continue

                if self.is_muted or self._async_stop.is_set():
                    continue

                if not self._should_send_mic_chunk(chunk):
                    self._echo_chunks_suppressed += 1
                    if self._echo_chunks_suppressed == 1 or self._echo_chunks_suppressed % 25 == 0:
                        trace(
                            "LIVE",
                            "echo_guard",
                            f"Echo-guard suppressed {self._echo_chunks_suppressed} low-RMS mic chunk(s) during speaker playback",
                            level="info",
                            meta={"suppressed": self._echo_chunks_suppressed},
                        )
                    continue

                await self._send_realtime(
                    session,
                    audio=types.Blob(data=_level_live_audio(chunk), mime_type="audio/pcm;rate=16000"),
                )
                was_streaming = True
                self._audio_chunks_in += 1
                if self._audio_chunks_in == 1 or self._audio_chunks_in % 20 == 0:
                    samples = np.frombuffer(chunk, dtype="<i2").astype(np.float32) / 32768.0
                    rms = float(np.sqrt(np.mean(np.square(samples)))) if samples.size else 0.0
                    peak = float(np.max(np.abs(samples))) if samples.size else 0.0
                    trace(
                        "LIVE",
                        "audio_in",
                        f"Mic chunk #{self._audio_chunks_in} sent (rms={rms:.4f}, peak={peak:.4f})",
                        level="info",
                        meta={
                            "chunks_in": self._audio_chunks_in,
                            "rms": round(rms, 4),
                            "peak": round(peak, 4),
                        },
                    )
        except asyncio.CancelledError:
            raise
        finally:
            if stream is not None:
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass

    async def _speaker_output_loop(self) -> None:
        """Play 24kHz 16-bit mono PCM audio from _speaker_queue with instant barge-in flush."""
        if not self.audio_enabled:
            return

        try:
            import sounddevice as sd
        except ImportError:
            trace("LIVE", "speaker_error", "Live speaker output requires sounddevice.", level="error")
            self._emit_error("Live speaker output requires sounddevice.")
            return

        speaker_queue = self._speaker_queue
        if speaker_queue is None:
            return

        def _output_callback(outdata: np.ndarray, frames: int, _time_info: Any, _status: Any) -> None:
            needed_bytes = frames * 2
            wrote_audio = False
            with self._playback_lock:
                available = len(self._playback_buffer)
                if available >= needed_bytes:
                    raw = bytes(self._playback_buffer[:needed_bytes])
                    del self._playback_buffer[:needed_bytes]
                    wrote_audio = True
                elif available > 0:
                    raw = bytes(self._playback_buffer) + (b"\x00" * (needed_bytes - available))
                    self._playback_buffer.clear()
                    wrote_audio = True
                else:
                    raw = b"\x00" * needed_bytes
            if wrote_audio:
                self._mark_speaker_active()
            outdata[:, 0] = np.frombuffer(raw, dtype="<i2")

        stream = None
        try:
            stream = sd.OutputStream(
                samplerate=self.OUTPUT_SAMPLE_RATE,
                channels=self.OUTPUT_CHANNELS,
                dtype="int16",
                blocksize=480,  # 20ms blocks at 24kHz for snappy interruption cut-off
                callback=_output_callback,
            )
            stream.start()
            trace(
                "LIVE",
                "speaker_started",
                f"Live speaker started @ {self.OUTPUT_SAMPLE_RATE}Hz PCM",
                level="ok",
                meta={"rate": self.OUTPUT_SAMPLE_RATE},
            )
        except Exception as exc:
            trace("LIVE", "speaker_error", f"Could not open speaker output stream: {exc}", level="error")
            self._emit_error(f"Could not open speaker output stream: {exc}")
            return

        try:
            while self._async_stop is not None and not self._async_stop.is_set():
                try:
                    chunk = await asyncio.wait_for(speaker_queue.get(), timeout=0.1)
                except asyncio.TimeoutError:
                    continue
                if not chunk or self._async_stop.is_set():
                    continue
                # Ensure even byte alignment for 16-bit PCM
                if len(chunk) % 2 == 1:
                    chunk = chunk[:-1]
                if not chunk:
                    continue
                with self._playback_lock:
                    self._playback_buffer.extend(chunk)
                    excess = len(self._playback_buffer) - self.MAX_PLAYBACK_BUFFER_BYTES
                    if excess > 0:
                        excess += excess % 2
                        del self._playback_buffer[:excess]
                self._mark_speaker_active()
        except asyncio.CancelledError:
            raise
        finally:
            with self._playback_lock:
                self._playback_buffer.clear()
            if stream is not None:
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass

    def _spawn_tool_calls(self, session: Any, calls: List[Any]) -> None:
        task = asyncio.create_task(self._execute_tool_calls(session, calls, self._user_turn))
        self._tool_tasks.add(task)
        task.add_done_callback(self._tool_tasks.discard)

    async def _execute_tool_calls(self, session: Any, calls: List[Any], turn=None) -> None:
        from google.genai import types

        lock = self._tool_lock
        if lock is None:
            return

        async with lock:
            try:
                await self._execute_tool_calls_locked(session, calls, turn)
            finally:
                # Clear recorded cursor once FLUX finishes a tool turn so normal user mouse movement
                # while Live Mode is idle does not trigger a false mouse_takeover on the next command.
                self.safety.clear_agent_cursor()

    async def _execute_tool_calls_locked(self, session: Any, calls: List[Any], turn=None) -> None:
        from google.genai import types

        mutation_failed = False
        for call in calls:
            with trace_attempt() as attempt_id:
                if self._async_stop is not None and self._async_stop.is_set():
                    return
                call_id = getattr(call, "id", None)
                if call_id is not None and str(call_id) in self._cancelled_tool_ids:
                    self._cancelled_tool_ids.discard(str(call_id))
                    continue

                name = str(getattr(call, "name", "") or "").strip()
                raw_args = getattr(call, "args", None)
                args = dict(raw_args) if isinstance(raw_args, dict) else {}
                if not name:
                    continue

                if mutation_failed and name not in {"list_windows", "find_ui_elements", "wait"}:
                    trace("LIVE", "tool_skipped", f"Skipped {name} after earlier failure",
                          meta={"tool": name, "call_id": str(call_id or "")})
                    skipped = types.FunctionResponse(
                        id=call_id, name=name,
                        response={"ok": False, "action": name,
                                  "error": "Previous action failed. Inspect the refreshed frame before continuing."},
                    )
                    await self._send_tool_response(session, [skipped])
                    continue

                started = time.monotonic()
                target = self._click_target(name, args)
                previous = self._failed_targets.get(target)
                retry_of = previous[1] if previous and started - previous[0] <= 30 else None
                call_meta = {"tool": name, "call_id": str(call_id or "")}
                if retry_of:
                    call_meta["retry_of"] = retry_of
                args_preview = str({k: v for k, v in args.items()
                                    if k in {"id", "x", "y", "clicks", "button", "amount", "seconds", "query", "element", "value"}
                                    and isinstance(v, (int, float, str))})[:160]
                trace(
                    "LIVE",
                    "tool_call",
                    f"Tool call: {name}({args_preview})",
                    level="info",
                    meta=call_meta,
                )
                is_settings_nav = (
                    name == "windows_settings"
                    and str(args.get("operation") or "").strip().lower() == "open_page"
                )
                is_visual_mutation = name in _VISUAL_MUTATION_TOOLS or is_settings_nav
                prior_map = self.os_executor.grounding
                prior_hwnd = getattr(prior_map, "hwnd", None)
                if is_visual_mutation:
                    self._visual_action_in_progress = True
                try:
                    try:
                        ambiguous_q = (
                            ambiguous_input_question(
                                self._turn_user_text,
                                snap=prior_map,
                                spoken_context=self._spoken_context,
                                has_pending_confirmation=bool(self._confirmed_risky),
                            )
                            if is_visual_mutation
                            else None
                        )
                        risk_gate = (
                            risky_action_confirmation_needed(
                                name,
                                args,
                                snap=prior_map,
                                user_text=self._turn_user_text,
                                confirmed=self._confirmed_risky,
                                confirm_sensitive=self.safety.confirm_sensitive,
                            )
                            if is_visual_mutation and not ambiguous_q
                            else None
                        )
                        mismatch = check_click(self._requested_label, name, args, prior_map,
                                               spoken_context=self._spoken_context)
                        if turn is not None and turn != self._user_turn:
                            result = {"ok": False, "action": name, "retry_blocked": True,
                                      "error": "New user input arrived. Re-evaluate the latest request."}
                        elif ambiguous_q:
                            result = {
                                "ok": False,
                                "action": name,
                                "status": "needs_user",
                                "retry_blocked": True,
                                "error": ambiguous_q,
                                "question": ambiguous_q,
                                "recovery": "Input is ambiguous. Stop calling tools and ask the user to clarify.",
                            }
                        elif risk_gate:
                            self._pending_confirmation = risk_gate["key"]
                            result = {
                                "ok": False,
                                "action": name,
                                "status": "needs_user",
                                "retry_blocked": True,
                                "requires_confirmation": True,
                                "risk_category": risk_gate["category"],
                                "error": risk_gate["question"],
                                "question": risk_gate["question"],
                                "recovery": "Ask the user to confirm before performing this action.",
                            }
                        elif mismatch:
                            result = mismatch
                            if result.get("target_status") in {"intent_mismatch", "ambiguous", "needs_clarification"}:
                                self._label_misses += 1
                                if self._label_misses >= 2 or result.get("retry_blocked"):
                                    result.update(retry_blocked=True, status="needs_user",
                                                  recovery="Stop retrying. Ask the user to confirm the full visible name.")
                        elif (retry_of and previous[2] >= 2 and previous[3] == self._user_turn
                              and name in (_CLICK_TOOLS | {"type_text"})):
                            result = {"ok": False, "action": name, "retry_blocked": True,
                                      "error": "Same control failed twice. Inspect window focus or an overlay before retrying."}
                        elif self._repeat_delivered(name, args, prior_hwnd):
                            result = {"ok": False, "action": name, "retry_blocked": True,
                                      "error": "Click already delivered here. Check the outcome and use a fresh id or label."}
                        elif self._repeat_rejected(name, args):
                            result = {"ok": False, "action": name, "retry_blocked": True,
                                      "error": "Same rejected area. Use a numbered control or inspect by label."}
                        else:
                            if name == "click_element" and getattr(self.os_executor, "_observation_invalid", False):
                                fresh_frame, fresh_snap = await self._settled_frame()
                                if self._is_stopped_or_aborted():
                                    return
                                if not fresh_frame.jpeg_bytes:
                                    raise ObservationError("No fresh screen available for the requested control.")
                                await self._publish_frame(session, fresh_frame, fresh_snap)
                                if self._is_stopped_or_aborted() or str(call_id) in self._cancelled_tool_ids:
                                    continue
                            if turn is not None and turn != self._user_turn:
                                raise ObservationError("Request changed during refresh. Inspect again.")
                            result = await asyncio.to_thread(self.os_executor.execute, name, args)
                    except AbortRequested as exc:
                        self._emit_error(str(exc))
                        if self._async_stop is not None:
                            self._async_stop.set()
                        return
                    except Exception as exc:
                        result = {"ok": False, "action": name, "error": str(exc)}

                    elapsed = round((time.monotonic() - started) * 1000)
                    call_meta["duration_ms"] = elapsed
                    if isinstance(result, dict):
                        result = dict(result)
                        if result.get("ok") and (
                            name in {"find_ui_elements", "list_windows", "set_slider"}
                            or (name in {"windows_settings", "setting_control"} and str(args.get("operation") or "").strip().lower() == "read")
                            or (name == "browser_control" and str(args.get("operation") or "").strip().lower() == "inspect")
                        ):
                            self._turn_read_performed = True
                        if is_visual_mutation and result.get("ok"):
                            if self._failed_targets:
                                self._action_succeeded_since_failure = True
                            self._last_left_click = None
                            if name == "click" and args.get("button", "left") == "left":
                                self._last_left_click = (time.monotonic(), prior_hwnd, float(args["x"]), float(args["y"]))
                        if name in {"find_ui_elements", "click_element", "scroll_until_visible"}:
                            self._target_query = self._requested_label or str(args.get("query") or "").strip()[:256]
                            self._target_until = time.monotonic() + 12
                        if is_visual_mutation and result.get("ok"):
                            self._target_query = ""
                        if name == "find_ui_elements" and result.get("ok"):
                            items = result.get("elements", [])
                            if self.video_enabled and self._target_query:
                                try:
                                    frame, snap = await self._settled_frame(recover_text=not items)
                                    if frame.jpeg_bytes and not self._is_stopped_or_aborted():
                                        await self._publish_frame(session, frame, snap)
                                        if snap.window_title == result.get("active_window"):
                                            self._attach_badges(items)
                                        else:
                                            result.update(ok=False, elements=[], count=0, exact_count=0,
                                                          error="Window changed during search. Inspect the new screen.",
                                                          active_window=snap.window_title)
                                        result["visible_controls"] = snap.to_prompt_table(limit=80)
                                        result["scan_truncated"] = snap.truncated or result.get("scan_truncated", False)
                                except Exception as exc:
                                    result["recovery"] = "Refresh the screen before acting on search results."
                                    trace("LIVE", "search_refresh_failed", str(exc), level="warn")
                            else:
                                self._attach_badges(items)
                        if result.get("retry_blocked"):
                            call_meta["retry_blocked"] = True
                        elif target:
                            if result.get("ok"):
                                self._failed_targets.pop(target, None)
                            else:
                                self._failed_targets = {k: v for k, v in self._failed_targets.items()
                                                        if started - v[0] <= 30}
                                failures = previous[2] if retry_of and previous[3] == self._user_turn else 0
                                self._failed_targets[target] = (started, attempt_id, failures + 1, self._user_turn)
                        if result.get("ok"):
                            summary = str(result.get("detail") or f"{name} succeeded")
                            if name == "list_windows":
                                summary = f"Listed {len(result.get('windows', []))} windows"
                            trace(
                                "LIVE",
                                "tool_result",
                                f"{name}: {summary}",
                                level="ok",
                                meta={**call_meta, "ok": True},
                            )
                            self._emit_step(summary)
                        else:
                            err_txt = str(result.get("error", "unknown error"))
                            trace(
                                "LIVE",
                                "tool_result",
                                f"{name} failed: {err_txt}",
                                level="warn" if result.get("retry_blocked") else "error",
                                meta={**call_meta, "ok": False},
                            )
                            self._emit_step(f"{name} failed: {err_txt}")
                    else:
                        result = {"ok": True, "result": str(result)}
                        trace(
                            "LIVE",
                            "tool_result",
                            f"{name}: {result['result'][:140]}",
                            level="ok",
                            meta={**call_meta, "ok": True},
                        )

                    if call_id is not None and str(call_id) in self._cancelled_tool_ids:
                        self._cancelled_tool_ids.discard(str(call_id))
                        continue

                    if self._is_stopped_or_aborted():
                        return

                    if is_visual_mutation and not result.get("ok"):
                        mutation_failed = True
                    if name in _CLICK_TOOLS and not result.get("ok"):
                        result.setdefault("recovery", "Inspect the new frame. Use the exact control id or label, not adjacent coordinates.")
                        if name in _COORDINATE_CLICKS and not result.get("retry_blocked") and all(
                                isinstance(args.get(k), (int, float)) for k in ("x", "y")):
                            hwnd = getattr(self.os_executor.grounding, "hwnd", None)
                            self._rejected_points.append(
                                (time.monotonic(), hwnd, args["x"], args["y"], self._last_gray))
                            self._rejected_points = self._rejected_points[-8:]
                    if is_visual_mutation and (result.get("ok") or name in _CLICK_TOOLS or name in {"scroll", "type_text"}):
                        delay = self._post_action_settle_delay("open_url" if is_settings_nav else name)
                        completed_wait = await self._sleep_interruptible_async(delay)
                        if not completed_wait:
                            return
                        if call_id is not None and str(call_id) in self._cancelled_tool_ids:
                            self._cancelled_tool_ids.discard(str(call_id))
                            continue
                        try:
                            frame, snap = await self._settled_frame(
                                recover_text=result.get("target_status") in {"missing", "unstable"})
                            changed = bool(frame.changed)
                            diff_score = round(float(frame.diff_score), 4)
                            if frame.jpeg_bytes and not self._is_stopped_or_aborted():
                                await self._publish_frame(session, frame, snap)
                                result["scan_truncated"] = snap.truncated or result.get("scan_truncated", False)
                                result["active_window"] = snap.window_title
                                if name in {"open_url", "open_app", "focus_window"} or is_settings_nav:
                                    result["visible_controls"] = snap.to_prompt_table(limit=80)
                                    result.setdefault(
                                        "next_step",
                                        "Verify active_window and the visible controls match the requested "
                                        "destination. If not, list_windows then focus_window before clicking.",
                                    )
                                if (name in _COORDINATE_CLICKS | {"click_id", "click_element"}
                                        or result.get("clicked")) and result.get("ok"):
                                    old_ids = {el.id for el in prior_map.elements} if prior_map else set()
                                    ordered = sorted(snap.elements, key=lambda el: el.id in old_ids)[:24]
                                    result["new_control_ids"] = [el.id for el in ordered if el.id not in old_ids]
                                    result["visible_controls"] = "\n".join(el.describe() for el in ordered)
                                    result.setdefault("next_step", "Check the expected outcome on the fresh screen before continuing.")
                                    if result.get("control_type") == "Hyperlink" and prior_map:
                                        result["next_step"] = link_feedback(prior_map, snap)
                                elif not result.get("ok"):
                                    result["visible_controls"] = snap.to_prompt_table(limit=80)
                                    self._attach_badges(result.get("available_elements", []))
                                    if name in {"type_text", "type_into_id"}:
                                        result["recovery"] = ("Check for partial text before retrying. Select the intended "
                                                              "input from this new frame. Use type_text after a verified "
                                                              "field_focused click. Never reuse an expired badge.")
                                trace(
                                    "LIVE",
                                    "post_action_frame",
                                    f"Post-action frame for {name} (changed={changed}, diff={diff_score})",
                                    level="info",
                                    meta={
                                        "tool": name,
                                        "grounded_count": len(snap),
                                        "action_ok": bool(result.get("ok")),
                                        "retry_blocked": bool(result.get("retry_blocked")),
                                        "changed": changed,
                                        "diff_score": diff_score,
                                        "frames_sent": self._video_frames_sent,
                                    },
                                )
                            result["screen_changed"] = changed
                            result["diff_score"] = diff_score
                            if name == "scroll":
                                verified = bool(result.get("effect_verified"))
                                trace("LIVE", "scroll_verification",
                                      "Directional pane movement detected" if verified else "Pane movement unconfirmed",
                                      level="ok" if verified else "warn",
                                      meta={"tool": name, "screen_changed": changed,
                                            "pane_diff": result.get("pane_diff"), "effect_verified": verified})
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:
                            # Never let a screen-capture error break tool response delivery.
                            result["effect_verified"] = False
                            mutation_failed = True
                            result["verification_error"] = str(exc)
                            self.os_executor.invalidate_observation()
                            self.screen.reset_diff()
                            self._last_gray = None
                            self._last_frame_ts = 0.0
                            if name in _CLICK_TOOLS:
                                result["recovery"] = "Frame refresh failed. Wait for a fresh frame before continuing."
                            trace("LIVE", "verification_error", f"Cannot verify {name}: {exc}", level="error", meta={"tool": name, "call_id": str(call_id or "")})
                    if is_visual_mutation:
                        ActionOutcome.record(name, result, mode="live", attempt_id=attempt_id)
                        if not result.get("effect_verified"):
                            result.setdefault(
                                "claim_policy",
                                "UNVERIFIED: Do NOT claim the task succeeded or report a target value unless verified=true.",
                            )
                        if result.get("control_type") in {"CheckBox", "Slider"} and not result.get("effect_verified"):
                            mutation_failed = True
                finally:
                    if is_visual_mutation:
                        self._visual_action_in_progress = False

                if self._is_stopped_or_aborted():
                    return

                fn_response = types.FunctionResponse(
                    id=call_id,
                    name=name,
                    response=result,
                )
                try:
                    await self._send_tool_response(session, [fn_response])
                except Exception as exc:
                    if not self._stop_event.is_set():
                        self._emit_error(f"Live tool response send failed: {exc}")

    async def _receive_loop(self, session: Any) -> None:
        """Process all incoming Gemini Live events (audio, transcripts, interruptions, tool calls)."""
        try:
            while self._async_stop is not None and not self._async_stop.is_set() and not self.safety.is_aborted:
                got_any = False
                saw_turn_complete = False
                async for response in session.receive():
                    got_any = True
                    if self._async_stop.is_set() or self.safety.is_aborted:
                        break

                    # 1. Handle tool call cancellations
                    cancellation = getattr(response, "tool_call_cancellation", None)
                    if cancellation is not None:
                        ids = getattr(cancellation, "ids", None) or []
                        for cid in ids:
                            self._cancelled_tool_ids.add(str(cid))

                    # 2. Handle server_content — process ALL parts and fields in every event
                    content = getattr(response, "server_content", None)
                    if content is not None:
                        if getattr(content, "interrupted", None) is True:
                            self._interruption_count += 1
                            self._speaker_active_until = 0.0
                            trace(
                                "LIVE",
                                "interrupted",
                                f"Barge-in interruption #{self._interruption_count} — speaker audio flushed",
                                level="warn",
                                meta={"count": self._interruption_count},
                            )
                            self._clear_speaker_queue()
                            self._flush_output_transcript()

                        in_tr = getattr(content, "input_transcription", None)
                        in_text = getattr(in_tr, "text", None) if in_tr is not None else None
                        if in_text:
                            if self._output_transcript_buf:
                                self._flush_output_transcript()
                            self._input_transcript_buf.append(str(in_text))

                        model_turn = getattr(content, "model_turn", None)
                        parts = getattr(model_turn, "parts", None) if model_turn is not None else None
                        if parts:
                            if self._input_transcript_buf:
                                self._flush_input_transcript()
                            for part in parts:
                                inline = getattr(part, "inline_data", None)
                                if inline is not None and getattr(inline, "data", None):
                                    self._enqueue_speaker_audio(inline.data)

                        out_tr = getattr(content, "output_transcription", None)
                        out_text = getattr(out_tr, "text", None) if out_tr is not None else None
                        if out_text:
                            if self._input_transcript_buf:
                                self._flush_input_transcript()
                            self._output_transcript_buf.append(str(out_text))

                        if getattr(content, "turn_complete", False):
                            saw_turn_complete = True
                            self._flush_input_transcript()
                            self._flush_output_transcript()
                        elif getattr(content, "generation_complete", False):
                            self._flush_input_transcript()
                            self._flush_output_transcript()

                    # 3. Handle asynchronous tool calls (NON_BLOCKING)
                    tool_call = getattr(response, "tool_call", None)
                    fn_calls = getattr(tool_call, "function_calls", None) if tool_call is not None else None
                    if fn_calls:
                        self._flush_input_transcript()
                        self._spawn_tool_calls(session, list(fn_calls))

                # google-genai AsyncSession.receive() exits after turn_complete; re-enter for next turn,
                # or exit cleanly on EOF (no messages or stream closed without turn_complete).
                if not got_any or not saw_turn_complete:
                    break
        except asyncio.CancelledError:
            raise
        finally:
            self._flush_input_transcript()
            self._flush_output_transcript()
            pending = list(self._tool_tasks)
            if pending:
                if (self._async_stop is not None and self._async_stop.is_set()) or self.safety.is_aborted:
                    for task in pending:
                        task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)

    async def _run_session(self) -> None:
        self._async_stop = asyncio.Event()
        self._send_lock = asyncio.Lock()
        self._tool_lock = asyncio.Lock()
        self._capture_lock = asyncio.Lock()
        self._speaker_queue = asyncio.Queue(maxsize=256)
        self._mic_queue = asyncio.Queue(maxsize=64)

        if self._stop_event.is_set():
            self._async_stop.set()
            return

        live_config = self._build_live_config()
        client = self._get_client()

        trace(
            "LIVE",
            "connecting",
            f"Connecting to Gemini Live ({self.model})...",
            level="info",
            meta={"model": self.model},
        )
        async with client.aio.live.connect(model=self.model, config=live_config) as session:
            with self._lock:
                self._session = session
                queued_texts = list(self._pending_texts)
                self._pending_texts.clear()
            self._ready_event.set()
            trace(
                "LIVE",
                "connected",
                f"Connected to Gemini Live ({self.model})",
                level="ok",
                meta={
                    "model": self.model,
                    "audio": self.audio_enabled,
                    "video": self.video_enabled,
                },
            )

            for text in queued_texts:
                if self._async_stop.is_set():
                    break
                await self._send_text_async(session, text)

            receive_task = asyncio.create_task(self._receive_loop(session))
            stop_wait_task = asyncio.create_task(self._async_stop.wait())
            bg_tasks: List[asyncio.Task] = []
            if self.video_enabled:
                bg_tasks.append(asyncio.create_task(self._video_stream_loop(session)))
            if self.audio_enabled:
                bg_tasks.append(asyncio.create_task(self._mic_input_loop(session)))
                bg_tasks.append(asyncio.create_task(self._speaker_output_loop()))

            try:
                done, _ = await asyncio.wait(
                    {receive_task, stop_wait_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                self._async_stop.set()
                if receive_task in done and not receive_task.cancelled():
                    exc = receive_task.exception()
                    if exc is not None:
                        raise exc
            finally:
                self._async_stop.set()
                for task in [stop_wait_task, receive_task, *bg_tasks]:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(stop_wait_task, receive_task, *bg_tasks, return_exceptions=True)
                with self._lock:
                    self._session = None

    def _thread_main(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        with self._lock:
            self._loop = loop
        disconnect_error: Optional[str] = None
        try:
            loop.run_until_complete(self._run_session())
        except Exception as exc:
            disconnect_error = str(exc)
            trace(
                "LIVE",
                "disconnected",
                f"Live session error ({self.model}): {exc}",
                level="error",
                meta={
                    "model": self.model,
                    "frames_sent": self._video_frames_sent,
                    "chunks_in": self._audio_chunks_in,
                    "chunks_out": self._audio_chunks_out,
                },
            )
            if not self._stop_event.is_set():
                self._emit_error(f"Gemini Live session ended: {exc}")
        finally:
            if disconnect_error is None:
                trace(
                    "LIVE",
                    "disconnected",
                    f"Live session disconnected ({self.model})",
                    level="info",
                    meta={
                        "model": self.model,
                        "frames_sent": self._video_frames_sent,
                        "chunks_in": self._audio_chunks_in,
                        "chunks_out": self._audio_chunks_out,
                    },
                )
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                pass
            finally:
                loop.close()

            with self._lock:
                self._loop = None
                self._session = None
                was_active = self._active
                self._active = False
                self._muted = False
                stopped_explicitly = self._stop_event.is_set()

            if stopped_explicitly or self.audio_enabled:
                self._clear_speaker_queue()
            if was_active:
                self._emit_state(False, False)
