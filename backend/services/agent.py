"""FLUX Phase 3 Hybrid Agent: Groq fast router/chat + Gemini Vision autonomous PC control."""

import re
import time
from typing import Callable, Dict, Optional

from backend import config
from backend.ai import GeminiVisionAgent, HybridRouter
from backend.os_control import AbortRequested, OSExecutor, SafetyGuard, ScreenCapture, WindowsController
from backend.services.groq_service import GroqService


CANCEL_RE = re.compile(
    r"^(?:cancel|never\s*mind|stop|abort|mat\s+karo|mat\s+bhejo|rehne\s+do|nahi\s+chahiye|chhod\s+do)[.!?]*$",
    re.IGNORECASE,
)


class FluxAgent:
    """Routes requests between Groq (fast chat / quota saver) and Gemini Vision (full PC control)."""

    FOLLOWUP_TTL_SECONDS = 300.0

    def __init__(
        self,
        groq: Optional[GroqService] = None,
        safety: Optional[SafetyGuard] = None,
        screen: Optional[ScreenCapture] = None,
        os_executor: Optional[OSExecutor] = None,
        router: Optional[HybridRouter] = None,
        vision: Optional[GeminiVisionAgent] = None,
        on_step: Optional[Callable[[str], None]] = None,
    ):
        self.safety = safety or SafetyGuard()
        self.screen = screen or ScreenCapture()
        self.os_executor = os_executor or OSExecutor(
            controller=WindowsController(safety=self.safety),
            safety=self.safety,
        )
        self.groq = groq or GroqService()
        self.router = router or HybridRouter(self.groq)
        self.on_step = on_step
        self.vision = vision or GeminiVisionAgent(
            os_executor=self.os_executor,
            screen=self.screen,
            safety=self.safety,
            api_key=config.GEMINI_API_KEY,
            model=config.GEMINI_MODEL,
            on_step=on_step,
        )
        self._pending: Dict[str, Dict[str, object]] = {}

    def abort(self, reason: str = "Stopped by user.") -> None:
        self.safety.abort(reason)

    def _get_pending(self, context: str) -> Optional[Dict[str, object]]:
        entry = self._pending.get(context)
        if not entry:
            return None
        if float(entry["expires"]) <= time.monotonic():
            self._pending.pop(context, None)
            return None
        return entry

    def handle(self, text: str, context: str = "desktop") -> str:
        request = text.strip()
        if not request:
            return "Please type or say what you need."

        self.safety.reset()
        pending = self._get_pending(context)

        # Quick local cancel for an active confirmation/clarification without wasting tokens.
        if pending and CANCEL_RE.fullmatch(request):
            self._pending.pop(context, None)
            return "Cancelled."

        has_gemini = bool(self.vision.api_key)
        has_groq = bool(self.groq.api_key)

        if not has_gemini and not has_groq:
            return "No AI API key configured. Open Settings -> Backend API Settings and enter Gemini and/or Groq keys."

        try:
            self.safety.check()
            mode = self.router.classify(
                request,
                has_gemini=has_gemini,
                has_groq=has_groq,
                has_pending_task=bool(pending),
            )

            if mode == "chat":
                self._pending.pop(context, None)
                return self.groq.ask(request)

            # PC Control / Screen Vision mode via Gemini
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

            outcome = self.vision.run(effective_goal, prior_context=prior_context)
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
