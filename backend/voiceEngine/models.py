"""Typed contracts for the standalone Voice & Unified Input Engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Optional


InputSource = Literal["voice", "chat", "telegram_voice", "telegram_text", "live"]
RouteMode = Literal["chat", "pc_control"]
IntentDomain = Literal["chat", "browser", "windows_setting", "desktop", "media", "general"]
ActionKind = Literal["chat", "navigate", "activate", "input", "toggle", "scroll", "open", "inspect"]


@dataclass(frozen=True)
class VoiceConfig:
    """Optional standalone configuration for STT & semantic routing."""

    groq_api_key: str = ""
    groq_audio_url: str = "https://api.groq.com/openai/v1/audio/transcriptions"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.1-flash-lite"
    whisper_model: str = "whisper-large-v3"
    whisper_language: str = ""


@dataclass(frozen=True)
class TranscriptResult:
    """Structured speech-to-text output."""

    text: str
    engine: str = "unknown"
    model: str = ""
    latency_ms: int = 0
    is_silence: bool = False


@dataclass(frozen=True)
class UserIntent:
    """Universal, zero-hardcode intent shared by Voice, Chat, Browser Engine, and Windows Settings."""

    raw_text: str
    normalized_text: str
    source: InputSource = "chat"
    mode: RouteMode = "chat"
    domain: IntentDomain = "general"
    action_kind: ActionKind = "chat"
    target_concept: str = ""
    value: str = ""
    language: str = "auto"
    confidence: float = 0.0
    used_llm: bool = False

    def focus_goal(self) -> str:
        """Return the best semantic search string for UI/PageMap grounding."""
        return self.target_concept.strip() or self.normalized_text

    def to_prompt_hint(self) -> str:
        """Compact, neutral intent hint for Vision/Live/Settings engines."""
        if self.mode == "chat":
            return ""
        parts = [
            f"source={self.source}",
            f"domain={self.domain}",
            f"action={self.action_kind}",
        ]
        if self.target_concept:
            parts.append(f"target={self.target_concept!r}")
        if self.value:
            parts.append(f"value={self.value!r}")
        return "Unified UserIntent: " + " | ".join(parts)
