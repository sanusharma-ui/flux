"""Hybrid AI layer: Groq fast router/chat + Gemini & NVIDIA NIM Vision + Gemini Live audio/video."""

from backend.ai.gemini_vision import GeminiVisionAgent, VisionOutcome
from backend.ai.live_session import GeminiLiveSession
from backend.ai.nvidia_vision import NvidiaChatService, NvidiaVisionAgent, list_nvidia_models
from backend.ai.router import HybridRouter

__all__ = [
    "GeminiLiveSession",
    "GeminiVisionAgent",
    "HybridRouter",
    "NvidiaChatService",
    "NvidiaVisionAgent",
    "VisionOutcome",
    "list_nvidia_models",
]
