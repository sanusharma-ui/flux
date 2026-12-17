"""Hybrid AI layer: Groq fast router/chat + Gemini & NVIDIA NIM Vision autonomous PC control."""

from backend.ai.gemini_vision import GeminiVisionAgent, VisionOutcome
from backend.ai.nvidia_vision import NvidiaChatService, NvidiaVisionAgent
from backend.ai.router import HybridRouter

__all__ = [
    "GeminiVisionAgent",
    "HybridRouter",
    "NvidiaChatService",
    "NvidiaVisionAgent",
    "VisionOutcome",
]
