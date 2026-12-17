"""FLUX Triple-Hybrid Agent: Groq fast chat + Gemini & NVIDIA NIM Vision auto-failover PC control."""

import re
import time
from typing import Callable, Dict, List, Optional, Tuple

from backend import config
from backend.ai import GeminiVisionAgent, HybridRouter, NvidiaChatService, NvidiaVisionAgent, VisionOutcome
from backend.os_control import AbortRequested, OSExecutor, SafetyGuard, ScreenCapture, WindowsController
from backend.services.groq_service import GroqService, is_ai_error


CANCEL_RE = re.compile(
    r"^(?:cancel|never\s*mind|stop|abort|mat\s+karo|mat\s+bhejo|rehne\s+do|nahi\s+chahiye|chhod\s+do)[.!?]*$",
    re.IGNORECASE,
)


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

    def _ask_gemini_text(self, prompt: str, system_prompt: Optional[str] = None) -> str:
        if not self.vision.api_key:
            return "Gemini API key is not configured."
        try:
            from google.genai import types
            client = self.vision._get_client()
            sys_text = system_prompt or (
                "You are FLUX, a concise, helpful Windows PC assistant. "
                "Reply naturally in the same language the user uses (English, Hindi, Hinglish, etc.)."
            )
            resp = client.models.generate_content(
                model=self.vision.model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=sys_text,
                    temperature=0.25,
                ),
            )
            txt = (getattr(resp, "text", None) or "").strip()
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

    def _handle_pure_chat(self, request: str) -> str:
        """Pure text chat (ZERO mouse/keyboard tools, ZERO screenshots)."""
        if self.groq.api_key:
            reply = self.groq.ask(request)
            if not is_ai_error(reply):
                return reply
        if self.vision_provider == "nvidia" and self.nvidia_chat.api_key:
            reply = self.nvidia_chat.ask(request, max_tokens=768)
            if not is_ai_error(reply):
                return reply
        if self.vision.api_key:
            reply = self._ask_gemini_text(request)
            if not is_ai_error(reply):
                return reply
        if self.nvidia_chat.api_key:
            return self.nvidia_chat.ask(request, max_tokens=768)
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

    def _run_vision_with_failover(self, goal: str, prior_context: str) -> VisionOutcome:
        providers = self._ordered_vision_providers()
        if not providers:
            return VisionOutcome(
                reply="No Vision API key configured. Open API Keys and enter a NVIDIA NIM or Gemini key."
            )

        last_outcome: Optional[VisionOutcome] = None
        for idx, (label, agent) in enumerate(providers):
            self.safety.check()
            outcome: VisionOutcome = agent.run(goal, prior_context=prior_context)
            last_outcome = outcome
            if not outcome.rate_limited:
                return outcome
            if idx + 1 < len(providers):
                next_label = providers[idx + 1][0]
                self._emit_step(f"{label} busy — switching to {next_label}...")
        return last_outcome or VisionOutcome(reply="Vision providers are temporarily unavailable.")

    def handle(self, text: str, context: str = "desktop") -> str:
        request = text.strip()
        if not request:
            return "Please type or say what you need."

        self.safety.reset()
        pending = self._get_pending(context)

        if pending and CANCEL_RE.fullmatch(request):
            self._pending.pop(context, None)
            return "Cancelled."

        has_vision = bool(self.vision.api_key or self.nvidia_vision.api_key)
        has_groq = bool(self.groq.api_key)

        if not has_vision and not has_groq:
            return "No AI API key configured. Click 'API Keys' to enter NVIDIA NIM, Gemini, or Groq keys."

        try:
            self.safety.check()
            mode = self.router.classify(
                request,
                has_vision=has_vision,
                has_groq=has_groq,
                has_pending_task=bool(pending),
            )

            if mode == "chat":
                self._pending.pop(context, None)
                return self._handle_pure_chat(request)

            prior_context = ""
            effective_goal = request
            if pending:
                self._pending.pop(context, None)
                effective_goal = str(pending["goal"])
                prior_context = (
                    f"Original goal: {pending['goal']}\n"
                    f"Prior actions:\n{pending['history']}\n"
                    f"Assistant asked: {pending['question']}\n"
                    f"User replied: {request}"
                )

            outcome = self._run_vision_with_failover(effective_goal, prior_context)
            if outcome.needs_followup:
                self._pending[context] = {
                    "goal": effective_goal,
                    "question": outcome.reply,
                    "history": outcome.history_summary,
                    "expires": time.monotonic() + self.FOLLOWUP_TTL_SECONDS,
                }
            return outcome.reply

        except AbortRequested as exc:
            self._pending.pop(context, None)
            return str(exc)
