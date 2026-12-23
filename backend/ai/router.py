"""Smart multilingual Hybrid Router: keeps chat out of PC-control tools across Groq, Gemini, or NVIDIA."""

import json
import re
from typing import Callable, Literal, Optional

from backend.services.groq_service import GroqService, is_ai_error
from backend.voiceEngine.models import InputSource, UserIntent
from backend.voiceEngine.semantic_intent import SemanticIntentParser

RouteMode = Literal["chat", "pc_control"]

# Obvious pure greetings / conversational small talk that should NEVER touch the screen or mouse.
PURE_CHAT_RE = re.compile(
    r"^(?:hi+|hello+|hey+|hlo+|yo+|namaste|namaskar|assalam\s*alaikum|good\s+(?:morning|afternoon|evening|night)|"
    r"how\s+are\s+you|kaise\s+ho|kya\s+haal\s+hai|what'?s\s+up|sup|who\s+are\s+you|tum\s+kaun\s+ho|"
    r"thanks?|thank\s+you|shukriya|dhanyawad|ok(?:ay)?|nice|cool|awesome|bye|goodbye)[!.,?\s]*$",
    re.IGNORECASE,
)

# Unmistakable desktop / screen-control requests in English & Hinglish (0ms fast-path, skips router LLM round-trip).
_PC_APP_TARGETS = (
    r"(?:notepad|chrome|google\s+chrome|microsoft\s+edge|ms\s+edge|firefox|youtube|whatsapp|"
    r"calculator|calc|vs\s*code|vscode|spotify|file\s+explorer|explorer|settings|gmail|outlook|"
    r"telegram|discord|ms\s+paint|cmd|terminal|powershell|task\s+manager|"
    r"microsoft\s+word|ms\s+word|excel|powerpoint|instagram|github|netflix)"
)
_PC_ACTION_VERBS = (
    r"(?:open(?!\s+source\b)|launch|start(?!\s+(?:of|with|by)\b)|close(?!\s+to\b)|quit|exit|"
    r"minimize|maximize|focus|switch|click|double[\s-]?click|right[\s-]?click|"
    r"dabao|daba\s+do|scroll|type(?!\s+of\b)|likh\w*|search|play|highlight|drag|press|"
    r"send|bhej\w*|khol\w*|chala\w*|band\s+kar\w*)"
)
_NON_ACTION_QUESTION_GUARD = (
    r"^(?!(?:(?:hey\s+)?flux[,:\s]+)?(?:please\s+|pls\s+|can\s+you\s+|could\s+you\s+)?"
    r"(?:what(?:'s|\s+(?:is|are|was|were))\b|how\s+(?:does|do|to|is|are|can\s+i)\b|"
    r"why\b|who\b|when\s+(?:did|was)\b|where\s+(?:is|are)\b|"
    r"explain\b|define\b|describe\b|tell\s+me\s+about\b|difference\s+between\b|meaning\s+of\b))"
    r"(?!.*\b(?:kya\s+hai|kya\s+hota\s+hai|kya\s+hoti\s+hai|kya\s+hote\s+hain|"
    r"kaise\s+kaam\s+karta\s+hai|ka\s+matlab)\b)"
)
OBVIOUS_PC_CONTROL_RE = re.compile(
    r"(?:"
    # 1. Explicit screen inspection / screenshot requests (always PC-control even when phrased as a question)
    r"\b(?:screen\s+(?:par|pe|mein|me)|(?:on|at)\s+(?:my\s+|the\s+)?screen|"
    r"what(?:'s|\s+is)\s+on\s+(?:my\s+|the\s+)?screen|mer[ei]\s+screen|"
    r"take\s+(?:a\s+)?(?:screenshot|screen\s+shot|screenshort)|"
    r"(?:screenshot|screen\s+shot|screenshort)\s+(?:lo|lelo|le\s+lo))\b"
    r"|"
    # 2-4. Desktop / UI actions (guarded against general knowledge / explanation questions)
    rf"{_NON_ACTION_QUESTION_GUARD}(?:"
    # 2. Imperative English desktop / UI actions at the start of the command
    r"(?:(?:hey\s+)?flux[,:\s]+)?(?:please\s+|pls\s+|kindly\s+|can\s+you\s+|could\s+you\s+)?"
    r"(?:open(?!\s+source\b)|launch|start(?!\s+(?:of|with|by)\b)|close(?!\s+to\b)|quit|exit|"
    r"minimize|maximize|focus|switch(?!\s+(?:statement|case)\b)\s+to|"
    r"click(?:\s+on)?|double[\s-]?click|right[\s-]?click|scroll(?:\s+(?:up|down|left|right))?|"
    r"type(?!\s+of\b)|press(?!\s+release\b)|drag|highlight|search|play(?!\s+(?:a\s+role|with\s+words)\b)|"
    r"go\s+to|navigate\s+to|visit|mute|unmute|turn\s+(?:on|off)|enable|disable)\b"
    r"|"
    # 3. Unmistakable Hinglish / Hindi desktop action verbs
    r".*\b(?:kholo|khol\s+do|khol\s+de|khol\s+kar|kholke|chalao|chala\s+do|chala\s+de|"
    r"band\s+karo|band\s+kar\s+do|band\s+kar\s+de|dabao|daba\s+do|chalu\s+kar(?:o|\s+do|\s+de)|"
    r"on\s+kar(?:o|\s+do|\s+de)|off\s+kar(?:o|\s+do|\s+de)|"
    r"likh\s+do|likho|(?:scroll|type|click|search|play|highlight|switch|focus)\s+karo)\b"
    r"|"
    # 4. Known Windows app / web target paired with an action verb in either order
    rf".*\b{_PC_ACTION_VERBS}\b.*\b{_PC_APP_TARGETS}\b"
    r"|"
    rf".*\b{_PC_APP_TARGETS}\b.*\b{_PC_ACTION_VERBS}\b"
    r")"
    r")",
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
        self._semantic_parser = SemanticIntentParser()

    def classify_intent(
        self,
        text: str,
        *,
        source: InputSource = "chat",
        has_gemini: bool = False,
        has_vision: Optional[bool] = None,
        has_groq: bool = False,
        has_pending_task: bool = False,
    ) -> UserIntent:
        """Unified Voice + Chat semantic intent parsing (zero phrase hardcoding)."""
        vision_available = has_gemini if has_vision is None else has_vision

        def _llm_ask(prompt: str, sys_prompt: str) -> str:
            if has_groq:
                raw = self.groq.ask(prompt, system_prompt=sys_prompt)
                if not is_ai_error(raw):
                    return raw
            if self.fallback_classifier is not None:
                raw = self.fallback_classifier(prompt, sys_prompt)
                if not is_ai_error(raw):
                    return raw
            return ""

        intent = self._semantic_parser.parse(
            text,
            source=source,
            has_pc_control=bool(vision_available),
            has_pending_task=has_pending_task,
            llm_ask=_llm_ask,
        )
        if not intent.used_llm and vision_available and not PURE_CHAT_RE.fullmatch(text.strip()):
            fallback_mode = self.classify(
                text,
                has_vision=vision_available,
                has_groq=has_groq,
                has_pending_task=has_pending_task,
            )
            if fallback_mode != intent.mode:
                return UserIntent(
                    raw_text=intent.raw_text,
                    normalized_text=intent.normalized_text,
                    source=intent.source,
                    mode=fallback_mode,
                    domain="general" if fallback_mode == "pc_control" else "chat",
                    action_kind="activate" if fallback_mode == "pc_control" else "chat",
                    target_concept=intent.target_concept,
                    value=intent.value,
                    language=intent.language,
                    confidence=intent.confidence,
                    used_llm=False,
                )
        return intent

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
        if OBVIOUS_PC_CONTROL_RE.search(clean):
            return "pc_control"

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

        # Default safely to chat if classification couldn't run.
        return "chat"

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
