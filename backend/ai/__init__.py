"""Hybrid AI layer: Groq fast router/chat + Gemini Vision autonomous PC-control agent."""

from backend.ai.gemini_vision import GeminiVisionAgent, VisionOutcome
from backend.ai.router import HybridRouter

__all__ = [
    "GeminiVisionAgent",
    "HybridRouter",
    "VisionOutcome",
]
