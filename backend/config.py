"""Local configuration for FLUX. Secrets are loaded from the root .env file."""

import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)

APP_NAME = os.getenv("ASSISTANT_NAME", "FLUX")

# Hybrid AI providers: Gemini (Vision / Live Screen Control) + Groq (Fast Text / Quota Saver)
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash").strip()
GEMINI_LIVE_MODEL = os.getenv("GEMINI_LIVE_MODEL", "gemini-3.8-live").strip()

GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
GROQ_MODEL = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile").strip()
GROQ_API_URL = os.getenv(
    "GROQ_API_URL", "https://api.groq.com/openai/v1/chat/completions"
).rstrip("/")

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
