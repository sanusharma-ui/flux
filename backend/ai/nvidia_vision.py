"""NVIDIA NIM (build.nvidia.com) OpenAI-compatible Vision PC-Control & Chat client."""

import base64
import json
import re
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
import requests

from backend import config
from backend.personality import CHAT_SYSTEM_PROMPT
from backend.ai.vision_engine import (
    ASK_USER_TOOL,
    VISION_SYSTEM_PROMPT_TEMPLATE,
    VISION_TOOLS,
    VisionControlEngine,
    VisionOutcome,
    build_vision_system_instruction,
    default_settle_delay,
    format_elements_preview,
)
from backend.os_control import OSExecutor, SafetyGuard, ScreenCapture
from backend.telemetry import trace


VISION_MODEL_HINTS = (
    "vl",
    "vision",
    "vlm",
    "multimodal",
    "maverick",
    "scout",
    "gemma-3",
    "gemma-4",
    "kimi",
    "phi-4-multimodal",
    "deepseek-v4",
)


def list_nvidia_models(api_key: str, endpoint: Optional[str] = None, vision_only: bool = True) -> List[str]:
    """Query NVIDIA NIM's live /v1/models endpoint so retired (410) model IDs are never guessed."""
    key = (api_key or "").strip()
    if not key:
        return []
    base = (endpoint or config.NVIDIA_API_URL).rstrip("/")
    if base.endswith("/chat/completions"):
        models_url = base[: -len("/chat/completions")] + "/models"
    else:
        models_url = base + "/models"
    try:
        res = requests.get(
            models_url,
            headers={"Authorization": f"Bearer {key}"},
            timeout=(8, 20),
        )
        res.raise_for_status()
        data = res.json()
        raw_ids = [
            str(item.get("id", "")).strip()
            for item in (data.get("data") or [])
            if isinstance(item, dict) and item.get("id")
        ]
    except Exception:
        return []

    if not vision_only:
        return raw_ids[:40]

    preferred = [m for m in raw_ids if any(hint in m.lower() for hint in VISION_MODEL_HINTS)]

    def _rank(model_id: str) -> tuple[int, str]:
        low = model_id.lower()
        if "nemotron" in low and "vl" in low:
            return (0, low)
        if "qwen" in low and "vl" in low:
            return (1, low)
        if "llama-4" in low or "vision" in low:
            return (2, low)
        return (3, low)

    preferred.sort(key=_rank)
    return (preferred or raw_ids)[:16]


class NvidiaChatService:
    """Lightweight text-only client for NVIDIA NIM (fallback when Groq is unset/unavailable)."""

    DEFAULT_SYSTEM = CHAT_SYSTEM_PROMPT

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        endpoint: Optional[str] = None,
    ):
        self.api_key = api_key if api_key is not None else config.NVIDIA_API_KEY
        self.model = model or config.NVIDIA_MODEL
        self.endpoint = (endpoint or config.NVIDIA_API_URL).rstrip("/")
        self._session = requests.Session()

    def ask(self, prompt: str, system_prompt: Optional[str] = None, max_tokens: int = 512) -> str:
        if not self.api_key:
            return "NVIDIA API key is not configured. Open API Keys and enter NVIDIA_API_KEY."
        try:
            response = self._session.post(
                self.endpoint,
                json={
                    "model": self.model,
                    "messages": [
                        {"role": "system", "content": system_prompt or self.DEFAULT_SYSTEM},
                        {"role": "user", "content": prompt},
                    ],
                    "temperature": 0.2,
                    "max_tokens": max_tokens,
                },
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                timeout=(10, 60),
            )
            if response.status_code in {401, 403}:
                return "NVIDIA API key was rejected. Check NVIDIA_API_KEY."
            if response.status_code in {404, 410}:
                return (
                    f"NVIDIA model '{self.model}' is retired/unavailable (HTTP {response.status_code}). "
                    "Click 'Fetch Live Models' to pick an active model."
                )
            if response.status_code in {429, 502, 503, 504}:
                return f"NVIDIA is temporarily unavailable (HTTP {response.status_code})."
            response.raise_for_status()
            data = response.json()
            choices = data.get("choices") or []
            msg = choices[0].get("message", {}) if choices else {}
            content = msg.get("content")
            if isinstance(content, list):
                content = " ".join(str(p.get("text", "")) for p in content if isinstance(p, dict)).strip()
            if not isinstance(content, str) or not content.strip():
                reasoning = msg.get("reasoning_content")
                if isinstance(reasoning, str) and reasoning.strip():
                    return reasoning.strip().splitlines()[-1][:200]
                return "NVIDIA returned an empty or invalid response."
            return content.strip()
        except requests.RequestException as exc:
            return f"NVIDIA is unavailable: {exc}"
        except (ValueError, IndexError, AttributeError, TypeError):
            return "NVIDIA returned invalid JSON."


class NvidiaVisionAgent:
    """Runs the Observe -> Ground -> Think -> Act -> Verify loop via NVIDIA NIM Vision + Tool Calling."""

    MAX_STEPS = 16
    MAX_CALLS_PER_STEP = 5

    def __init__(
        self,
        os_executor: OSExecutor,
        screen: ScreenCapture,
        safety: SafetyGuard,
        *,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        endpoint: Optional[str] = None,
        on_step: Optional[Callable[[str], None]] = None,
        http_post: Optional[Callable[..., Any]] = None,
    ):
        self.os_executor = os_executor
        self.screen = screen
        self.safety = safety
        self.api_key = api_key if api_key is not None else config.NVIDIA_API_KEY
        self.model = model or config.NVIDIA_MODEL
        self.endpoint = (endpoint or config.NVIDIA_API_URL).rstrip("/")
        self.on_step = on_step
        if http_post is not None:
            self._session: Optional[requests.Session] = None
            self._http_post = http_post
        else:
            self._session = requests.Session()
            self._http_post = self._session.post

    def _build_system_instruction(self) -> str:
        return build_vision_system_instruction(self.safety.confirm_sensitive)

    @staticmethod
    def _build_openai_tools() -> List[Dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": item["name"],
                    "description": item["description"],
                    "parameters": item["parameters"],
                },
            }
            for item in VISION_TOOLS
        ]

    @staticmethod
    def _valid_tool_names() -> set[str]:
        return {item["name"] for item in VISION_TOOLS}

    def _call_model(
        self,
        jpeg_bytes: bytes,
        prompt_text: str,
        extra_images: Optional[Sequence[bytes]] = None,
    ) -> Dict[str, Any]:
        b64 = base64.b64encode(jpeg_bytes).decode("ascii")
        user_content: List[Dict[str, Any]] = [
            {"type": "text", "text": prompt_text},
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{b64}"},
            },
        ]
        if extra_images:
            for extra in extra_images:
                eb64 = base64.b64encode(extra).decode("ascii")
                user_content.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{eb64}"},
                    }
                )
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": self._build_system_instruction()},
                {"role": "user", "content": user_content},
            ],
            "tools": self._build_openai_tools(),
            "tool_choice": "auto",
            "temperature": 0.1,
            "max_tokens": 1024,
        }
        response = self._http_post(
            self.endpoint,
            json=payload,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            timeout=(12, 90),
        )
        if response.status_code in {401, 403}:
            raise PermissionError("NVIDIA API key was rejected (401/403). Check NVIDIA_API_KEY.")
        if response.status_code in {404, 410}:
            raise ConnectionError(
                f"NVIDIA model '{self.model}' is retired or unavailable (HTTP {response.status_code}). "
                "Click 'Fetch Live Models' to pick an active model."
            )
        if response.status_code in {429, 502, 503, 504}:
            raise ConnectionError(f"HTTP {response.status_code}: NVIDIA model temporarily unavailable or rate limited.")
        response.raise_for_status()
        return response.json()

    @classmethod
    def _extract_calls_and_text(cls, data: Dict[str, Any]) -> Tuple[List[Tuple[str, Dict[str, Any]]], str]:
        choices = data.get("choices") or []
        message = choices[0].get("message", {}) if choices else {}
        calls: List[Tuple[str, Dict[str, Any]]] = []

        raw_tool_calls = message.get("tool_calls") or []
        for tc in raw_tool_calls:
            fn = tc.get("function") if isinstance(tc, dict) else None
            if not isinstance(fn, dict):
                continue
            name = str(fn.get("name", "")).strip()
            raw_args = fn.get("arguments", {})
            if isinstance(raw_args, str):
                try:
                    args = json.loads(raw_args) if raw_args.strip() else {}
                except ValueError:
                    args = {}
            elif isinstance(raw_args, dict):
                args = raw_args
            else:
                args = {}
            if name:
                calls.append((name, args))

        content = message.get("content")
        if isinstance(content, list):
            text = " ".join(str(p.get("text", "")) for p in content if isinstance(p, dict)).strip()
        elif isinstance(content, str):
            text = content.strip()
        else:
            text = ""

        # Fallback: some VLMs emit a JSON tool call object inside plain text instead of tool_calls.
        if not calls and text:
            fallback_calls = cls._parse_json_tool_fallback(text)
            if fallback_calls:
                return fallback_calls, ""

        return calls, text

    @classmethod
    def _parse_json_tool_fallback(cls, text: str) -> List[Tuple[str, Dict[str, Any]]]:
        valid = cls._valid_tool_names()
        fenced = re.search(r"```(?:json)?\s*(\{.*?\}|\[.*?\])\s*```", text, re.S)
        candidate = fenced.group(1) if fenced else text.strip()
        if not (candidate.startswith("{") or candidate.startswith("[")):
            return []
        try:
            parsed = json.loads(candidate)
        except ValueError:
            return []
        items = parsed if isinstance(parsed, list) else [parsed]
        found: List[Tuple[str, Dict[str, Any]]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or item.get("tool") or "").strip()
            args = item.get("arguments") or item.get("args") or item.get("parameters") or {}
            if name in valid and isinstance(args, dict):
                found.append((name, args))
        return found

    @staticmethod
    def _format_api_error(exc: Exception) -> Tuple[str, bool]:
        msg = str(exc)
        lowered = msg.lower()
        if isinstance(exc, PermissionError) or "401" in lowered or "403" in lowered:
            return (msg, False)
        return (f"NVIDIA NIM error: {msg}", True)

    @staticmethod
    def _settle_delay(tool_name: str) -> float:
        return default_settle_delay(tool_name)

    @staticmethod
    def _format_elements_preview(elements: Any, limit: int = 8) -> str:
        return format_elements_preview(elements, limit=limit)

    def run(
        self,
        user_goal: str,
        *,
        prior_context: str = "",
        max_steps: Optional[int] = None,
        task_state: Optional[Any] = None,
        ephemeral_correction: str = "",
    ) -> VisionOutcome:
        if not self.api_key:
            trace(
                "AI",
                "vision_error",
                "NVIDIA API key is not configured.",
                level="error",
                meta={"provider": "NVIDIA NIM", "model": self.model},
            )
            return VisionOutcome(
                reply="NVIDIA API key is not configured. Open API Keys and enter NVIDIA_API_KEY."
            )

        engine = VisionControlEngine(
            provider_name="NVIDIA NIM",
            model_name=self.model,
            os_executor=self.os_executor,
            screen=self.screen,
            safety=self.safety,
            call_model=self._call_model,
            extract_calls_and_text=self._extract_calls_and_text,
            format_error=self._format_api_error,
            settle_delay=self._settle_delay,
            on_step=self.on_step,
        )
        return engine.run(
            user_goal,
            prior_context=prior_context,
            max_steps=max_steps or self.MAX_STEPS,
            task_state=task_state,
            ephemeral_correction=ephemeral_correction,
        )
