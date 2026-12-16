"""Local configuration. Set secrets through environment variables."""

import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)

APP_NAME = os.getenv("ASSISTANT_NAME", "FLUX")
OPENWEATHER_API_KEY = os.getenv("OPENWEATHER_API_KEY", "")
DEFAULT_CITY = os.getenv("DEFAULT_CITY", "Nagpur")
AI_ENDPOINT_URL = os.getenv(
    "AI_ENDPOINT_URL", "https://preconceptional-roland-nondisposable.ngrok-free.dev"
).rstrip("/")
FRIDAY_API_KEY = os.getenv("FRIDAY_API_KEY", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
GROQ_ENABLED = os.getenv("GROQ_ENABLED", "false").strip().lower() in {
    "1", "true", "yes", "on"
}
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
GROQ_MODEL = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile").strip()
GROQ_API_URL = os.getenv(
    "GROQ_API_URL", "https://api.groq.com/openai/v1/chat/completions"
).rstrip("/")
BROWSER_CHANNEL = os.getenv("BROWSER_CHANNEL", "chrome").strip().lower()

# Gmail uses user-granted OAuth, never the account password.
GMAIL_ENABLED = os.getenv("GMAIL_ENABLED", "false").strip().lower() == "true"
GMAIL_CLIENT_ID = os.getenv("GMAIL_CLIENT_ID", "").strip()
GMAIL_CLIENT_SECRET = os.getenv("GMAIL_CLIENT_SECRET", "").strip()
GMAIL_REFRESH_TOKEN = os.getenv("GMAIL_REFRESH_TOKEN", "").strip()

# Telegram access is opt-in. Keep the token in .env, never in source control.
TELEGRAM_ENABLED = os.getenv("TELEGRAM_ENABLED", "false").lower() == "true"
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_ALLOWED_USER_IDS = os.getenv("TELEGRAM_ALLOWED_USER_IDS", "").strip()
TELEGRAM_WHISPER_MODEL = os.getenv("TELEGRAM_WHISPER_MODEL", "base").strip()
TELEGRAM_VOICE_LANGUAGE = os.getenv("TELEGRAM_VOICE_LANGUAGE", "").strip()
