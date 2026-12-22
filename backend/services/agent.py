"""FLUX Triple-Hybrid Agent: Groq fast chat + Gemini & NVIDIA NIM Vision auto-failover PC control."""

import inspect
import re
import time
from typing import Callable, Dict, List, Optional, Tuple

from backend import config
from backend.control import TaskState, sanitize_task_text
from backend.personality import CHAT_SYSTEM_PROMPT
from backend.ai import GeminiVisionAgent, HybridRouter, NvidiaChatService, NvidiaVisionAgent, VisionOutcome
from backend.os_control import AbortRequested, OSExecutor, SafetyGuard, SafetyViolation, ScreenCapture, WindowsController
from backend.services.groq_service import GroqService, is_ai_error
from backend.telemetry import trace


CANCEL_RE = re.compile(
    r"^(?:cancel|never\s*mind|stop|abort|mat\s+karo|mat\s+bhejo|rehne\s+do|nahi\s+chahiye|chhod\s+do)[.!?]*$",
    re.IGNORECASE,
)

_SCREENSHOT_NOUN = r"(?:screenshot|screen\s+shot|screenshort|ss|स्क्रीनशॉट)"
_DESKTOP_SCREENSHOT_PATTERNS = (
    re.compile(rf"^{_SCREENSHOT_NOUN}$", re.IGNORECASE),
    re.compile(
        rf"^(?:take|capture|grab|save|click|get)(?:\s+me)?\s+(?:(?:a|an|the|my|one|current|desktop|laptop|full)\s+)*{_SCREENSHOT_NOUN}"
        r"(?:\s+of\s+(?:my\s+|the\s+)?(?:screen|desktop|laptop|display))?"
        r"(?:\s+(?:for\s+me|now|right\s+now|please|pls))?$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:capture|save)\s+(?:my\s+|the\s+)?(?:screen|desktop)$",
        re.IGNORECASE,
    ),
    re.compile(
        rf"^(?:(?:ek|mera|mere\s+laptop\s+ka|mere\s+screen\s+ka|screen\s+ka)\s+)?{_SCREENSHOT_NOUN}"
        r"\s+(?:lo|le\s+lo|lelo|leke\s+save\s+karo|save\s+karo|save\s+kar\s+do|kheench\s+lo|lo\s+na|लो|ले\s+लो)$",
        re.IGNORECASE,
    ),
)


def is_desktop_screenshot_request(text: str) -> bool:
    """Return True for direct single-action screenshot requests (English, Hinglish, and common typos)."""
    cleaned = " ".join(text.strip().split()).rstrip(".!?")
    if cleaned.lower() == "/screenshot":
        return True
    cleaned = re.sub(
        r"^(?:(?:hey\s+)?flux[,:\s]+)?(?:(?:please|pls|kindly|can\s+you|could\s+you|would\s+you)\s+)+",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"^(?:(?:hey\s+)?flux[,:\s]+)", "", cleaned, flags=re.IGNORECASE).strip()
    return any(pat.fullmatch(cleaned) for pat in _DESKTOP_SCREENSHOT_PATTERNS)


def _extract_gemini_text(response: object) -> str:
    """Extract text parts from a google-genai response without triggering non-text part stderr warnings."""
    candidates = getattr(response, "candidates", None)
    if candidates:
        chunks: List[str] = []
        first = candidates[0]
        content = getattr(first, "content", None)
        parts = getattr(content, "parts", None) or []
        for part in parts:
            if getattr(part, "thought", False):
                continue
            part_text = getattr(part, "text", None)
            if isinstance(part_text, str) and part_text:
                chunks.append(part_text)
        return "".join(chunks).strip()
    return (getattr(response, "text", None) or "").strip()


class FluxAgent:
    """Routes requests across Groq (chat) and Gemini / NVIDIA NIM (vision PC control with auto-failover)."""

    FOLLOWUP_TTL_SECONDS = 300.0

    def __init__(
        self,
        groq: Optional[GroqService] = None,
        safety: Optional[SafetyGuard] = None,
        screen: Optional[ScreenCapture] = None,
        os_executor: Optional[OSExecutor] = None,
        router: Optional[HybridRouter] = None,
        vision: Optional[GeminiVisionAgent] = None,
        nvidia_vision: Optional[NvidiaVisionAgent] = None,
        nvidia_chat: Optional[NvidiaChatService] = None,
        vision_provider: Optional[str] = None,
        on_step: Optional[Callable[[str], None]] = None,
    ):
        self.safety = safety or SafetyGuard()
        self.screen = screen or ScreenCapture()
        self.os_executor = os_executor or OSExecutor(
            controller=WindowsController(safety=self.safety),
            safety=self.safety,
            screen=self.screen,
        )
        self.groq = groq or GroqService()
        self.on_step = on_step
        self.vision_provider = (vision_provider or config.VISION_PROVIDER or "auto").strip().lower()
        self.vision = vision or GeminiVisionAgent(
            os_executor=self.os_executor,
            screen=self.screen,
            safety=self.safety,
            api_key=config.GEMINI_API_KEY,
            model=config.GEMINI_MODEL,
            on_step=on_step,
        )
        self.nvidia_vision = nvidia_vision or NvidiaVisionAgent(
            os_executor=self.os_executor,
            screen=self.screen,
            safety=self.safety,
            api_key=config.NVIDIA_API_KEY,
            model=config.NVIDIA_MODEL,
            endpoint=config.NVIDIA_API_URL,
            on_step=on_step,
        )
        self.nvidia_chat = nvidia_chat or NvidiaChatService(
            api_key=config.NVIDIA_API_KEY,
            model=config.NVIDIA_MODEL,
            endpoint=config.NVIDIA_API_URL,
        )
        self.router = router or HybridRouter(
            self.groq,
            fallback_classifier=self._classify_text_fallback,
        )
        self._pending: Dict[str, Dict[str, object]] = {}
        self.last_task_state: Optional[TaskState] = None

    def _ask_gemini_text(self, prompt: str, system_prompt: Optional[str] = None) -> str:
        if not self.vision.api_key:
            return "Gemini API key is not configured."
        try:
            from google.genai import types
            client = self.vision._get_client()
            sys_text = system_prompt or CHAT_SYSTEM_PROMPT
            resp = client.models.generate_content(
                model=self.vision.model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=sys_text,
                    temperature=0.25,
                ),
            )
            txt = _extract_gemini_text(resp)
            return txt or "Gemini returned an empty response."
        except Exception as exc:
            return f"Gemini is unavailable: {exc}"

    def _classify_text_fallback(self, prompt: str, system_prompt: str) -> str:
        if self.vision.api_key:
            res = self._ask_gemini_text(prompt, system_prompt=system_prompt)
            if not is_ai_error(res):
                return res
        if self.nvidia_chat.api_key:
            return self.nvidia_chat.ask(prompt, system_prompt=system_prompt, max_tokens=256)
        return ""

    @staticmethod
    def _model_label(obj: object, fallback: str) -> str:
        val = getattr(obj, "model", None)
        return val if isinstance(val, str) and val.strip() else fallback

    def _handle_pure_chat(self, request: str) -> str:
        """Pure text chat (ZERO mouse/keyboard tools, ZERO screenshots)."""
        if self.groq.api_key:
            groq_model = self._model_label(self.groq, config.GROQ_MODEL)
            t0 = time.perf_counter()
            reply = self.groq.ask(request)
            latency_ms = int(round((time.perf_counter() - t0) * 1000))
            if not is_ai_error(reply):
                trace(
                    "AI",
                    "chat",
                    f"Groq/{groq_model} replied in {latency_ms}ms",
                    level="ok",
                    meta={"provider": "Groq", "model": groq_model, "latency_ms": latency_ms},
                )
                return reply
            trace(
                "AI",
                "chat_failover",
                f"Groq/{groq_model} error ({latency_ms}ms): {reply}",
                level="warn",
                meta={"provider": "Groq", "model": groq_model, "latency_ms": latency_ms},
            )
        if self.vision_provider == "nvidia" and self.nvidia_chat.api_key:
            nv_model = self._model_label(self.nvidia_chat, config.NVIDIA_MODEL)
            t0 = time.perf_counter()
            reply = self.nvidia_chat.ask(request, max_tokens=768)
            latency_ms = int(round((time.perf_counter() - t0) * 1000))
            if not is_ai_error(reply):
                trace(
                    "AI",
                    "chat",
                    f"NVIDIA NIM/{nv_model} replied in {latency_ms}ms",
                    level="ok",
                    meta={"provider": "NVIDIA NIM", "model": nv_model, "latency_ms": latency_ms},
                )
                return reply
            trace(
                "AI",
                "chat_failover",
                f"NVIDIA NIM/{nv_model} error ({latency_ms}ms): {reply}",
                level="warn",
                meta={"provider": "NVIDIA NIM", "model": nv_model, "latency_ms": latency_ms},
            )
        if self.vision.api_key:
            gem_model = self._model_label(self.vision, config.GEMINI_MODEL)
            t0 = time.perf_counter()
            reply = self._ask_gemini_text(request)
            latency_ms = int(round((time.perf_counter() - t0) * 1000))
            if not is_ai_error(reply):
                trace(
                    "AI",
                    "chat",
                    f"Gemini/{gem_model} replied in {latency_ms}ms",
                    level="ok",
                    meta={"provider": "Gemini", "model": gem_model, "latency_ms": latency_ms},
                )
                return reply
            trace(
                "AI",
                "chat_failover",
                f"Gemini/{gem_model} error ({latency_ms}ms): {reply}",
                level="warn",
                meta={"provider": "Gemini", "model": gem_model, "latency_ms": latency_ms},
            )
        if self.nvidia_chat.api_key:
            nv_model = self._model_label(self.nvidia_chat, config.NVIDIA_MODEL)
            t0 = time.perf_counter()
            reply = self.nvidia_chat.ask(request, max_tokens=768)
            latency_ms = int(round((time.perf_counter() - t0) * 1000))
            ok = not is_ai_error(reply)
            trace(
                "AI",
                "chat" if ok else "chat_error",
                f"NVIDIA NIM/{nv_model} {'replied' if ok else 'error'} ({latency_ms}ms)"
                + ("" if ok else f": {reply}"),
                level="ok" if ok else "error",
                meta={"provider": "NVIDIA NIM", "model": nv_model, "latency_ms": latency_ms},
            )
            return reply
        trace("AI", "chat_error", "No working AI provider available for chat. Check API Keys.", level="error")
        return "No working AI provider available for chat. Check API Keys."

    def abort(self, reason: str = "Stopped by user.") -> None:
        self.safety.abort(reason)

    def _emit_step(self, text: str) -> None:
        if self.on_step:
            try:
                self.on_step(text)
            except Exception:
                pass

    def _ordered_vision_providers(self) -> List[Tuple[str, object]]:
        gemini_ready = bool(self.vision.api_key)
        nvidia_ready = bool(self.nvidia_vision.api_key)
        providers: List[Tuple[str, object]] = []
        if self.vision_provider == "nvidia":
            if nvidia_ready:
                providers.append(("NVIDIA NIM", self.nvidia_vision))
            if gemini_ready:
                providers.append(("Gemini", self.vision))
        else:
            if gemini_ready:
                providers.append(("Gemini", self.vision))
            if nvidia_ready:
                providers.append(("NVIDIA NIM", self.nvidia_vision))
        return providers

    def _get_pending(self, context: str) -> Optional[Dict[str, object]]:
        entry = self._pending.get(context)
        if not entry:
            return None
        if float(entry["expires"]) <= time.monotonic():
            self._pending.pop(context, None)
            return None
        return entry

    @staticmethod
    def _invoke_vision_agent(
        agent: object,
        goal: str,
        prior_context: str,
        task_state: TaskState,
        ephemeral_correction: str = "",
    ) -> VisionOutcome:
        run_fn = getattr(agent, "run")
        kwargs: Dict[str, object] = {"prior_context": prior_context}
        try:
            sig = inspect.signature(run_fn)
            has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
            if has_var_kw or "task_state" in sig.parameters:
                kwargs["task_state"] = task_state
            if has_var_kw or "ephemeral_correction" in sig.parameters:
                kwargs["ephemeral_correction"] = ephemeral_correction
        except (TypeError, ValueError):
            kwargs["task_state"] = task_state
            kwargs["ephemeral_correction"] = ephemeral_correction
        return run_fn(goal, **kwargs)

    def _run_vision_with_failover(
        self,
        goal: str,
        prior_context: str,
        task_state: TaskState,
        ephemeral_correction: str = "",
    ) -> VisionOutcome:
        providers = self._ordered_vision_providers()
        if not providers:
            trace("AI", "vision_error", "No Vision API key configured.", level="error")
            task_state.transition("blocked")
            return VisionOutcome(
                reply="No Vision API key configured. Open API Keys and enter a NVIDIA NIM or Gemini key.",
                status="blocked",
            )

        last_outcome: Optional[VisionOutcome] = None
        for idx, (label, agent) in enumerate(providers):
            self.safety.check()
            outcome: VisionOutcome = self._invoke_vision_agent(
                agent,
                goal,
                prior_context,
                task_state,
                ephemeral_correction=ephemeral_correction,
            )
            last_outcome = outcome
            if not outcome.rate_limited:
                return outcome
            if idx + 1 < len(providers):
                next_label = providers[idx + 1][0]
                trace(
                    "AI",
                    "failover",
                    f"{label} busy/unavailable — switching to {next_label} ({outcome.reply[:160]})",
                    level="warn",
                    meta={
                        "from": label,
                        "to": next_label,
                        "task_id": task_state.task_id,
                        "carried_steps": len(task_state.completed_steps),
                        "needs_reconciliation": task_state.needs_reconciliation,
                    },
                )
                self._emit_step(f"{label} busy — switching to {next_label}...")
        if not task_state.is_terminal:
            task_state.transition("unknown")
        return last_outcome or VisionOutcome(reply="Vision providers are temporarily unavailable.", status="unknown")

    def handle(self, text: str, context: str = "desktop", source: str = "chat") -> str:
        request = text.strip()
        if not request:
            return "Please type or say what you need."

        bound = self.safety.bound_task_info()
        acquired_gen: Optional[int] = None
        if bound is None:
            try:
                acquired_gen = self.safety.acquire_lease(context)
            except SafetyViolation as exc:
                return str(exc)

        try:
            if acquired_gen is not None:
                with self.safety.bind_task(acquired_gen, owner=context):
                    return self._handle_leased(request, context=context, generation=acquired_gen, source=source)
            return self._handle_leased(request, context=context, generation=bound[0], source=source)
        finally:
            if acquired_gen is not None:
                self.safety.release_lease(context, acquired_gen)

    def _handle_leased(self, request: str, *, context: str, generation: int, source: str = "chat") -> str:
        pending = self._get_pending(context)

        if pending and CANCEL_RE.fullmatch(request):
            old_state = pending.get("task_state")
            if isinstance(old_state, TaskState):
                old_state.resolve_outstanding()
                old_state.transition("cancelled")
                self.last_task_state = old_state
            self._pending.pop(context, None)
            return "Cancelled."

        if not pending and is_desktop_screenshot_request(request):
            try:
                self.safety.check()
                self._emit_step("Capturing screenshot...")
                res = self.os_executor.execute("take_screenshot", {})
                if res.get("ok"):
                    path = res.get("path", "")
                    w = res.get("width", "")
                    h = res.get("height", "")
                    dims = f" ({w}x{h})" if w and h else ""
                    return f"Screenshot saved to `{path}`{dims}."
                return f"Could not save screenshot: {res.get('error', 'unknown error')}"
            except AbortRequested as exc:
                trace("ERROR", "abort", f"Agent stopped: {exc}", level="error")
                return str(exc)

        has_vision = bool(self.vision.api_key or self.nvidia_vision.api_key)
        has_groq = bool(self.groq.api_key)

        if not has_vision and not has_groq:
            return "No AI API key configured. Click 'API Keys' to enter NVIDIA NIM, Gemini, or Groq keys."

        task_state: Optional[TaskState] = None
        try:
            self.safety.check()
            intent = None
            classify_intent_fn = getattr(self.router, "classify_intent", None)
            if callable(classify_intent_fn):
                intent = classify_intent_fn(
                    request,
                    source=source,
                    has_vision=has_vision,
                    has_groq=has_groq,
                    has_pending_task=bool(pending),
                )
                mode = intent.mode
            else:
                mode = self.router.classify(
                    request,
                    has_vision=has_vision,
                    has_groq=has_groq,
                    has_pending_task=bool(pending),
                )
            trace(
                "AI",
                "router",
                f"mode={mode} | source={source} | context={context}",
                level="info",
                meta={
                    "mode": mode,
                    "source": source,
                    "context": context,
                    "has_pending": bool(pending),
                    "domain": getattr(intent, "domain", ""),
                    "action_kind": getattr(intent, "action_kind", ""),
                },
            )

            if mode == "chat":
                self._pending.pop(context, None)
                return self._handle_pure_chat(request)

            prior_context = ""
            effective_goal = request
            ephemeral_correction = ""
            if pending:
                self._pending.pop(context, None)
                effective_goal = str(pending["goal"])
                prev_state = pending.get("task_state")
                if isinstance(prev_state, TaskState):
                    task_state = prev_state
                    task_state.generation = generation
                    task_state.owner = context
                    task_state.transition("observe")
                ephemeral_correction = sanitize_task_text(request, 200)
                prior_context = (
                    f"Original goal: {pending['goal']}\n"
                    f"Prior actions:\n{pending['history']}\n"
                    f"Assistant asked: {pending['question']}\n"
                    f"User replied: {ephemeral_correction}"
                )

            if task_state is None:
                task_state = TaskState.start(effective_goal, owner=context, generation=generation)
            self.last_task_state = task_state

            intent_hint = intent.to_prompt_hint() if intent is not None else ""
            if intent_hint:
                prior_context = f"{intent_hint}\n{prior_context}".strip() if prior_context else intent_hint

            outcome = self._run_vision_with_failover(
                effective_goal,
                prior_context,
                task_state,
                ephemeral_correction=ephemeral_correction,
            )
            if outcome.needs_followup:
                self._pending[context] = {
                    "goal": effective_goal,
                    "question": outcome.reply,
                    "history": outcome.history_summary,
                    "task_state": task_state,
                    "expires": time.monotonic() + self.FOLLOWUP_TTL_SECONDS,
                }
            return outcome.reply

        except AbortRequested as exc:
            if task_state is not None:
                task_state.transition("cancelled")
                self.last_task_state = task_state
            self._pending.pop(context, None)
            trace("ERROR", "abort", f"Agent stopped: {exc}", level="error")
            return str(exc)
