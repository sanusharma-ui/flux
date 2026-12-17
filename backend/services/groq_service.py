"""Groq chat-completions client for fast multilingual responses and quota-saving text tasks."""

from typing import Optional
import requests

from backend import config


ERROR_PREFIXES = (
    "Groq API key",
    "Groq is unavailable",
    "Groq returned",
    "Gemini API key",
    "Gemini is unavailable",
    "Gemini is temporarily",
    "NVIDIA API key",
    "NVIDIA model",
    "NVIDIA is",
    "NVIDIA returned",
    "NVIDIA NIM",
)


def is_ai_error(text: object) -> bool:
    if not isinstance(text, str):
        return False
    return text.startswith(ERROR_PREFIXES)


class GroqService:
    DEFAULT_SYSTEM = (
        "You are FLUX, a concise, helpful Windows PC assistant. "
        "Reply naturally in the same language the user uses (English, Hindi, Hinglish, etc.). "
        "Keep answers clear and brief."
    )

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None, endpoint: Optional[str] = None):
        self.api_key = api_key if api_key is not None else config.GROQ_API_KEY
        self.model = model or config.GROQ_MODEL
        self.endpoint = (endpoint or config.GROQ_API_URL).rstrip("/")
        self._session = requests.Session()

    def ask(self, prompt: str, system_prompt: Optional[str] = None) -> str:
        if not self.api_key:
            return "Groq API key is not configured. Open Settings -> Backend API Settings and enter GROQ_API_KEY."
        messages = [
            {"role": "system", "content": system_prompt or self.DEFAULT_SYSTEM},
            {"role": "user", "content": prompt},
        ]
        try:
            response = self._session.post(
                self.endpoint,
                json={
                    "model": self.model,
                    "messages": messages,
                    "temperature": 0.25,
                },
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                timeout=(8, 60),
            )
            if response.status_code in {401, 403}:
                return "Groq API key was rejected. Check GROQ_API_KEY in Settings."
            response.raise_for_status()
            data = response.json()
            choices = data.get("choices")
            reply = choices[0].get("message", {}).get("content") if choices else None
            if not isinstance(reply, str) or not reply.strip():
                return "Groq returned an empty or invalid response."
            return reply.strip()
        except requests.RequestException as exc:
            return f"Groq is unavailable: {exc}"
        except (ValueError, IndexError, AttributeError, TypeError):
            return "Groq returned invalid JSON. Check the Groq API response."
