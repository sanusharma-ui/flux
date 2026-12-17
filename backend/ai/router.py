"""Smart multilingual Hybrid Router: saves Gemini quota by routing pure chat to Groq."""

import json
import re
from typing import Literal, Optional

from backend.services.groq_service import GroqService, is_ai_error

RouteMode = Literal["chat", "pc_control"]

ROUTER_SYSTEM_PROMPT = """You are a strict intent router for FLUX, a Windows PC-control AI assistant.
Understand the user's message in ANY language (English, Hindi, Hinglish, Marathi, Spanish, etc.).
Decide whether fulfilling the request requires seeing the user's screen OR controlling/interacting with their Windows PC.

Return ONLY valid JSON: {"mode":"chat"} or {"mode":"pc_control"}.

Choose "pc_control" when the user wants ANY of:
- Opening, closing, switching, or using any app or website (Chrome, YouTube, WhatsApp, Notepad, VS Code, Explorer, Settings, Spotify, Calculator, etc.)
- Clicking, scrolling, typing, writing into an app, sending a message/email/DM, playing media, searching online, changing PC settings, volume/brightness
- Looking at, reading, summarizing, or explaining what is currently on their screen ("mere screen par kya hai", "check this error", "read this")

Choose "chat" ONLY when the user asks a pure knowledge, conversation, coding explanation, translation, brainstorming, or Q&A question that does NOT need viewing or touching the PC."""


class HybridRouter:
    """Classifies multilingual requests into 'chat' (Groq) vs 'pc_control' (Gemini Vision)."""

    def __init__(self, groq: Optional[GroqService] = None):
        self.groq = groq or GroqService()

    def classify(
        self,
        text: str,
        *,
        has_gemini: bool,
        has_groq: bool,
        has_pending_task: bool = False,
    ) -> RouteMode:
        if has_pending_task and has_gemini:
            return "pc_control"
        if not has_gemini:
            return "chat"
        if not has_groq:
            # Only Gemini configured — let Gemini handle both screen tasks and chat directly.
            return "pc_control"

        raw = self.groq.ask(
            f"User message: {json.dumps(text.strip(), ensure_ascii=False)}",
            system_prompt=ROUTER_SYSTEM_PROMPT,
        )
        if is_ai_error(raw):
            # If Groq fails transiently, let Gemini handle the request.
            return "pc_control"

        parsed = self._parse_mode(raw)
        return parsed or "pc_control"

    @staticmethod
    def _parse_mode(raw: str) -> Optional[RouteMode]:
        cleaned = raw.strip()
        match = re.search(r"\{[^{}]*\}", cleaned)
        candidate = match.group(0) if match else cleaned
        try:
            data = json.loads(candidate)
            mode = str(data.get("mode", "")).strip().lower()
            if mode in {"chat", "pc_control"}:
                return mode  # type: ignore[return-value]
        except (ValueError, AttributeError):
            pass
        lowered = cleaned.lower()
        if '"chat"' in lowered or lowered == "chat":
            return "chat"
        if '"pc_control"' in lowered or lowered == "pc_control":
            return "pc_control"
        return None
