"""Use the project .env in development and per-user storage in installed builds."""

import os
import sys
from pathlib import Path
from dotenv import load_dotenv

def settings_file(module_file=__file__):
    if not getattr(sys, "frozen", False):
        return Path(module_file).resolve().parents[1] / ".env"
    # Electron supplies its userData directory. Never write into the install tree.
    root = Path(os.environ.get("FLUX_DATA_DIR") or Path.home() / ".flux")
    root.mkdir(parents=True, exist_ok=True)
    return root / ".env"


load_dotenv(settings_file(), override=False)
APP_NAME = os.getenv("ASSISTANT_NAME", "FLUX")

# Vision provider priority: "auto" (Gemini -> NVIDIA failover), "nvidia" (NVIDIA first), "gemini" (Gemini first)
VISION_PROVIDER = os.getenv("VISION_PROVIDER", "auto").strip().lower()
if VISION_PROVIDER not in {"auto", "nvidia", "gemini"}:
    VISION_PROVIDER = "auto"

# NVIDIA NIM (OpenAI-compatible Vision + Chat via build.nvidia.com)
NVIDIA_API_KEY = os.getenv("NVIDIA_API_KEY", "").strip()
NVIDIA_MODEL = os.getenv("NVIDIA_MODEL", "nvidia/nemotron-3.5-super-vl-120b-a12b").strip()
NVIDIA_API_URL = os.getenv(
    "NVIDIA_API_URL", "https://integrate.api.nvidia.com/v1/chat/completions"
).rstrip("/")

# Gemini (Screen Vision + Phase 4 Live Audio/Video Stream)
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.1-flash-lite").strip()
GEMINI_LIVE_MODEL = os.getenv("GEMINI_LIVE_MODEL", "gemini-3.8-live").strip()

# Background continuous wake-word loop (off by default so Whisper doesn't compete with chat; Listen 6s always works)
WAKE_WORD_ENABLED = os.getenv("WAKE_WORD_ENABLED", "false").strip().lower() in {
    "1", "true", "yes", "on",
}

# Groq (Fast Multilingual Chat & Quota Saver + Fast whisper-large-v3 Audio API)
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
GROQ_MODEL = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile").strip()
GROQ_API_URL = os.getenv(
    "GROQ_API_URL", "https://api.groq.com/openai/v1/chat/completions"
).rstrip("/")
GROQ_AUDIO_URL = os.getenv(
    "GROQ_AUDIO_URL", "https://api.groq.com/openai/v1/audio/transcriptions"
).rstrip("/")

# Desktop Voice Recognition (whisper-large-v3 via Groq API if key set, else local faster-whisper)
WHISPER_MODEL = os.getenv("WHISPER_MODEL", "whisper-large-v3").strip()
WHISPER_LANGUAGE = os.getenv("WHISPER_LANGUAGE", "").strip()

# Windows OS Control Safety
FLUX_MOUSE_TAKEOVER_GUARD = os.getenv("FLUX_MOUSE_TAKEOVER_GUARD", "true").strip().lower() in {
    "1", "true", "yes", "on",
}
FLUX_CONFIRM_SENSITIVE = os.getenv("FLUX_CONFIRM_SENSITIVE", "true").strip().lower() in {
    "1", "true", "yes", "on",
}

# Optional Weather
OPENWEATHER_API_KEY = os.getenv("OPENWEATHER_API_KEY", "").strip()
DEFAULT_CITY = os.getenv("DEFAULT_CITY", "Nagpur").strip()

# Optional Telegram remote access
TELEGRAM_ENABLED = os.getenv("TELEGRAM_ENABLED", "false").strip().lower() == "true"
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_ALLOWED_USER_IDS = os.getenv("TELEGRAM_ALLOWED_USER_IDS", "").strip()
TELEGRAM_WHISPER_MODEL = os.getenv("TELEGRAM_WHISPER_MODEL", "base").strip()
TELEGRAM_VOICE_LANGUAGE = os.getenv("TELEGRAM_VOICE_LANGUAGE", "").strip()
