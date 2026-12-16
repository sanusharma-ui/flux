"""FLUX Phase 2 core agent: wires OSExecutor, ScreenCapture, SafetyGuard, and Groq chat."""

from typing import Optional

from backend.os_control import AbortRequested, OSExecutor, SafetyGuard, ScreenCapture, WindowsController
from backend.services.groq_service import GroqService


class FluxAgent:
    """Core assistant entry point. Phase 3 adds the Hybrid Gemini Vision-Action loop here."""

    def __init__(
        self,
        groq: Optional[GroqService] = None,
        safety: Optional[SafetyGuard] = None,
        screen: Optional[ScreenCapture] = None,
        os_executor: Optional[OSExecutor] = None,
    ):
        self.safety = safety or SafetyGuard()
        self.screen = screen or ScreenCapture()
        self.os_executor = os_executor or OSExecutor(
            controller=WindowsController(safety=self.safety),
            safety=self.safety,
        )
        self.groq = groq or GroqService()

    def abort(self, reason: str = "Stopped by user.") -> None:
        self.safety.abort(reason)

    def handle(self, text: str, context: str = "desktop") -> str:
        request = text.strip()
        if not request:
            return "Please type or say what you need."
        self.safety.reset()
        try:
            self.safety.check()
            return self.groq.ask(request)
        except AbortRequested as exc:
            return str(exc)
