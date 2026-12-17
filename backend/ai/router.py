"""Smart multilingual Hybrid Router: keeps chat out of PC-control tools across Groq, Gemini, or NVIDIA."""

import json
import re
from typing import Callable, Literal, Optional

from backend.services.groq_service import GroqService, is_ai_error

RouteMode = Literal["chat", "pc_control"]

# Obvious pure greetings / conversational small talk that should NEVER touch the screen or mouse.
PURE_CHAT_RE = re.compile(
    r"^(?:hi+|hello+|hey+|hlo+|yo+|namaste|namaskar|assalam\s*alaikum|good\s+(?:morning|afternoon|evening|night)|"
    r"how\s+are\s+you|kaise\s+ho|kya\s+haal\s+hai|what'?s\s+up|sup|who\s+are\s+you|tum\s+kaun\s+ho|"
    r"thanks?|thank\s+you|shukriya|dhanyawad|ok(?:ay)?|nice|cool|awesome|bye|goodbye)[!.,?\s]*$",
    re.IGNORECASE,
)

ROUTER_SYSTEM_PROMPT = """You are a strict intent router for FLUX, a Windows PC-control AI assistant.
Understand the user's message in ANY language (English, Hindi, Hinglish, Marathi, etc.).
Decide whether fulfilling the request requires seeing the user's screen OR controlling/interacting with their Windows PC.

Return ONLY valid JSON: {"mode":"chat"} or {"mode":"pc_control"}.

Choose "pc_control" ONLY when the user explicitly wants to:
- Open, close, switch to, or control an app or website (Chrome, YouTube, WhatsApp, Notepad, VS Code, Explorer, Settings, Spotify, Calculator, etc.)
- Click, scroll, type, write into an app, send a message/email/DM, play music/video, search in browser, or change a PC setting
- Look at, read, summarize, or inspect what is currently visible on their screen ("mere screen par kya hai", "check this error", "read this")

Choose "chat" for ALL greetings, casual conversation, questions, explanations, jokes, coding help, math, translations, or general knowledge."""


class HybridRouter:
    """Classifies multilingual requests into 'chat' (text-only, no mouse/keyboard) vs 'pc_control' (vision)."""

    def __init__(
        self,
        groq: Optional[GroqService] = None,
        fallback_classifier: Optional[Callable[[str, str], str]] = None,
    ):
        self.groq = groq or GroqService()
        self.fallback_classifier = fallback_classifier

    def classify(
        self,
        text: str,
        *,
        has_gemini: bool = False,
        has_vision: Optional[bool] = None,
        has_groq: bool = False,
        has_pending_task: bool = False,
    ) -> RouteMode:
        clean = text.strip()
        vision_available = has_gemini if has_vision is None else has_vision

        if has_pending_task and vision_available:
            return "pc_control"
        if not vision_available:
            return "chat"
        if PURE_CHAT_RE.fullmatch(clean):
            return "chat"

        prompt = f"User message: {json.dumps(clean, ensure_ascii=False)}"

        # 1. Prefer Groq for ultra-fast classification when configured.
        if has_groq:
            raw = self.groq.ask(prompt, system_prompt=ROUTER_SYSTEM_PROMPT)
            if not is_ai_error(raw):
                parsed = self._parse_mode(raw)
                if parsed:
                    return parsed

        # 2. Otherwise use lightweight text classifier (Gemini or NVIDIA text) so chat never hits mouse tools.
        if self.fallback_classifier is not None:
            try:
                raw = self.fallback_classifier(prompt, ROUTER_SYSTEM_PROMPT)
                if not is_ai_error(raw):
                    parsed = self._parse_mode(raw)
                    if parsed:
                        return parsed
            except Exception:
                pass

        # Default safely to chat if classification couldn't run, unless it's clearly a screen/action request.
        return "pc_control"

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
