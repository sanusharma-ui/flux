"""Gemini Vision autonomous Windows PC-control adapter backed by VisionControlEngine."""

from typing import Any, Callable, Dict, List, Optional, Sequence

from backend import config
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


class GeminiVisionAgent:
    """Runs the Observe -> Ground -> Think -> Act -> Verify loop powered by Gemini multimodal function calling."""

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
        on_step: Optional[Callable[[str], None]] = None,
        client_factory: Optional[Callable[[str], Any]] = None,
    ):
        self.os_executor = os_executor
        self.screen = screen
        self.safety = safety
        self.api_key = api_key if api_key is not None else config.GEMINI_API_KEY
        self.model = model or config.GEMINI_MODEL
        self.on_step = on_step
        self._client_factory = client_factory
        self._client: Any = None

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        if self._client_factory is not None:
            self._client = self._client_factory(self.api_key)
            return self._client
        from google import genai
        self._client = genai.Client(api_key=self.api_key)
        return self._client

    def _build_system_instruction(self) -> str:
        return build_vision_system_instruction(self.safety.confirm_sensitive)

    def _build_tools(self) -> List[Any]:
        from google.genai import types

        declarations = [
            types.FunctionDeclaration(
                name=item["name"],
                description=item["description"],
                parameters_json_schema=item["parameters"],
            )
            for item in VISION_TOOLS
        ]
        return [types.Tool(function_declarations=declarations)]

    def _call_model(
        self,
        jpeg_bytes: bytes,
        prompt_text: str,
        extra_images: Optional[Sequence[bytes]] = None,
    ) -> Any:
        from google.genai import types

        client = self._get_client()
        cfg = types.GenerateContentConfig(
            system_instruction=self._build_system_instruction(),
            tools=self._build_tools(),
            temperature=0.1,
        )
        contents: List[Any] = [
            types.Part.from_bytes(data=jpeg_bytes, mime_type="image/jpeg"),
        ]
        if extra_images:
            for extra in extra_images:
                contents.append(types.Part.from_bytes(data=extra, mime_type="image/jpeg"))
        contents.append(prompt_text)
        return client.models.generate_content(
            model=self.model,
            contents=contents,
            config=cfg,
        )

    @staticmethod
    def _extract_calls_and_text(response: Any) -> tuple[List[tuple[str, Dict[str, Any]]], str]:
        calls: List[tuple[str, Dict[str, Any]]] = []
        raw_calls = getattr(response, "function_calls", None)
        if raw_calls:
            for call in raw_calls:
                name = str(getattr(call, "name", "") or "").strip()
                raw_args = getattr(call, "args", None)
                args = dict(raw_args) if isinstance(raw_args, dict) else {}
                if name:
                    calls.append((name, args))

        # Read text parts directly from candidates to avoid google-genai's noisy stderr
        # warning when thought_signature or function_call parts are present.
        candidates = getattr(response, "candidates", None)
        if candidates:
            chunks: List[str] = []
            first = candidates[0]
            content = getattr(first, "content", None)
            parts = getattr(content, "parts", None) or []
            for part in parts:
                if getattr(part, "thought", False):
                    continue
                part_text = getattr(part, "text", None)
                if isinstance(part_text, str) and part_text:
                    chunks.append(part_text)
            return calls, "".join(chunks).strip()

        text = ""
        try:
            text = (getattr(response, "text", None) or "").strip()
        except Exception:
            text = ""
        return calls, text

    @staticmethod
    def _format_api_error(exc: Exception, model: str) -> tuple[str, bool]:
        msg = str(exc)
        lowered = msg.lower()
        if any(
            tok in lowered
            for tok in (
                "429",
                "503",
                "502",
                "504",
                "resource_exhausted",
                "quota",
                "rate limit",
                "unavailable",
                "high demand",
                "overloaded",
            )
        ):
            return (
                f"Gemini is temporarily busy/rate-limited ({msg[:120]}).",
                True,
            )
        if "401" in lowered or "403" in lowered or "api_key_invalid" in lowered or "permission_denied" in lowered:
            return ("Gemini API key was rejected. Check GEMINI_API_KEY in API Keys.", False)
        if "404" in lowered or "not found" in lowered:
            return (
                f"Gemini model '{model}' was not found for your key. Update GEMINI_MODEL in API Keys.",
                False,
            )
        return (f"Gemini is unavailable: {msg}", True)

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
                "Gemini API key is not configured.",
                level="error",
                meta={"provider": "Gemini", "model": self.model},
            )
            return VisionOutcome(
                reply="Gemini API key is not configured. Open Settings -> Backend API Settings and enter GEMINI_API_KEY."
            )

        engine = VisionControlEngine(
            provider_name="Gemini",
            model_name=self.model,
            os_executor=self.os_executor,
            screen=self.screen,
            safety=self.safety,
            call_model=self._call_model,
            extract_calls_and_text=self._extract_calls_and_text,
            format_error=lambda exc: self._format_api_error(exc, self.model),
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
