"""Unified Voice + Chat Semantic Intent Parser (zero phrase/site/setting hardcoding)."""

from __future__ import annotations

import json
import re
from typing import Any, Callable, Optional

from backend.voiceEngine.models import (
    ActionKind,
    InputSource,
    IntentDomain,
    RouteMode,
    UserIntent,
)

# Only pure 1-2 word greetings/acknowledgements skip the semantic LLM call (0ms fast-path).
PURE_GREETING_RE = re.compile(
    r"^(?:hi+|hello+|hey+|hlo+|yo+|namaste|namaskar|assalam\s*alaikum|"
    r"good\s+(?:morning|afternoon|evening|night)|"
    r"how\s+are\s+you|kaise\s+ho|kya\s+haal\s+hai|what'?s\s+up|sup|"
    r"thanks?|thank\s+you|shukriya|dhanyawad|ok(?:ay)?|nice|cool|awesome|bye|goodbye)[!.,?\s]*$",
    re.IGNORECASE,
)

_VALID_DOMAINS = frozenset({"chat", "browser", "windows_setting", "desktop", "media", "general"})
_VALID_ACTIONS = frozenset({"chat", "navigate", "activate", "input", "toggle", "scroll", "open", "inspect"})

SEMANTIC_INTENT_SYSTEM_PROMPT = """You are a universal semantic intent parser for FLUX, a multilingual Windows PC assistant.
Understand the user's message in ANY language (English, Hindi, Hinglish, Marathi, etc.) regardless of phrasing.
Input may come from Voice STT or Chat Panel — treat both identically.

Return ONLY valid JSON with these keys:
{
  "mode": "chat" | "pc_control",
  "domain": "chat" | "browser" | "windows_setting" | "desktop" | "media" | "general",
  "action_kind": "chat" | "navigate" | "activate" | "input" | "toggle" | "scroll" | "open" | "inspect",
  "target_concept": "short core noun/concept of what the user wants to act on, or empty string",
  "value": "text to type, search query, or setting value if any, else empty string",
  "language": "en" | "hi" | "hinglish" | "other"
}

Rules:
- Choose mode="pc_control" ONLY when the user wants to see/inspect their screen OR operate/change something on their PC, browser, apps, media, or Windows settings.
- Choose mode="chat", domain="chat", action_kind="chat" for greetings, general knowledge questions, explanations, coding help, math, translations, or casual conversation.
- Never copy filler words ("karo", "please", "me jaao", "wale pe") into target_concept; keep target_concept concise (e.g. "history", "dark mode", "search", "bluetooth", "downloads")."""


def normalize_user_input(text: str) -> str:
    """Normalize raw voice transcript or chat text without altering meaning."""
    return " ".join(str(text or "").replace("\x00", "").split()).strip()


class SemanticIntentParser:
    """Zero-hardcode semantic parser shared across Voice, Chat Panel, and Telegram."""

    def __init__(
        self,
        llm_ask: Optional[Callable[[str, str], str]] = None,
    ):
        self.llm_ask = llm_ask

    @staticmethod
    def _extract_json(raw: str) -> Optional[dict[str, Any]]:
        cleaned = str(raw or "").strip()
        if not cleaned:
            return None
        match = re.search(r"\{[^{}]*\}", cleaned, re.S)
        candidate = match.group(0) if match else cleaned
        try:
            data = json.loads(candidate)
            return data if isinstance(data, dict) else None
        except ValueError:
            return None

    def parse(
        self,
        text: str,
        *,
        source: InputSource = "chat",
        has_pc_control: bool = True,
        has_pending_task: bool = False,
        llm_ask: Optional[Callable[[str, str], str]] = None,
    ) -> UserIntent:
        """Parse any voice or chat message into a structured UserIntent."""
        clean = normalize_user_input(text)
        if not clean:
            return UserIntent(raw_text=text, normalized_text="", source=source, mode="chat", domain="chat", action_kind="chat")

        if has_pending_task and has_pc_control:
            return UserIntent(
                raw_text=text,
                normalized_text=clean,
                source=source,
                mode="pc_control",
                domain="general",
                action_kind="activate",
                target_concept=clean[:80],
                confidence=0.9,
                used_llm=False,
            )

        if not has_pc_control or PURE_GREETING_RE.fullmatch(clean):
            return UserIntent(
                raw_text=text,
                normalized_text=clean,
                source=source,
                mode="chat",
                domain="chat",
                action_kind="chat",
                confidence=0.95,
                used_llm=False,
            )

        ask_fn = llm_ask or self.llm_ask
        if ask_fn is not None:
            prompt = f"Input source: {source}\nUser message: {json.dumps(clean, ensure_ascii=False)}"
            try:
                raw = ask_fn(prompt, SEMANTIC_INTENT_SYSTEM_PROMPT)
                data = self._extract_json(raw)
                if data:
                    raw_mode = str(data.get("mode", "")).strip().lower()
                    if raw_mode in {"chat", "pc_control"}:
                        mode: RouteMode = raw_mode  # type: ignore[assignment]
                        raw_dom = str(data.get("domain", "general")).strip().lower()
                        domain: IntentDomain = (
                            raw_dom if raw_dom in _VALID_DOMAINS else ("chat" if mode == "chat" else "general")
                        )  # type: ignore[assignment]
                        raw_act = str(data.get("action_kind", "chat" if mode == "chat" else "activate")).strip().lower()
                        action_kind: ActionKind = (
                            raw_act if raw_act in _VALID_ACTIONS else ("chat" if mode == "chat" else "activate")
                        )  # type: ignore[assignment]
                        target = str(data.get("target_concept") or "").strip()[:80]
                        value = str(data.get("value") or "").strip()[:160]
                        lang = str(data.get("language") or "auto").strip().lower()[:16] or "auto"
                        return UserIntent(
                            raw_text=text,
                            normalized_text=clean,
                            source=source,
                            mode=mode,
                            domain=domain,
                            action_kind=action_kind,
                            target_concept=target,
                            value=value,
                            language=lang,
                            confidence=0.9,
                            used_llm=True,
                        )
            except Exception:
                pass

        return UserIntent(
            raw_text=text,
            normalized_text=clean,
            source=source,
            mode="chat",
            domain="chat",
            action_kind="chat",
            confidence=0.4,
            used_llm=False,
        )
