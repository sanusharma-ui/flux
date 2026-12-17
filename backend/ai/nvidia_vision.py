"""NVIDIA NIM (build.nvidia.com) OpenAI-compatible Vision PC-Control & Chat client."""

import base64
import json
import re
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
import requests

from backend import config
from backend.ai.gemini_vision import ASK_USER_TOOL, VISION_SYSTEM_PROMPT_TEMPLATE, VisionOutcome
from backend.os_control import AbortRequested, OSExecutor, SafetyGuard, ScreenCapture, TOOL_DECLARATIONS
from backend.telemetry import trace


VISION_MODEL_HINTS = ("vl", "vision", "vlm", "multimodal", "maverick", "scout", "gemma-3", "gemma-4", "kimi", "phi-4-multimodal", "deepseek-v4")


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
    # Sort preferred models so nemotron / qwen / llama / deepseek vision models appear first.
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

    DEFAULT_SYSTEM = (
        "You are FLUX, a concise, helpful Windows PC assistant. "
        "Reply naturally in the same language the user uses (English, Hindi, Hinglish, etc.). "
        "Keep answers clear and brief."
    )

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
                return f"NVIDIA model '{self.model}' is retired/unavailable (HTTP {response.status_code}). Click 'Fetch Live Models' to pick an active model."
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
    """Runs the Observe -> Think -> Act -> Verify loop via NVIDIA NIM Vision + Tool Calling."""

    MAX_STEPS = 14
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

    def _emit_step(self, text: str) -> None:
        if self.on_step:
            try:
                self.on_step(text)
            except Exception:
                pass

    def _build_system_instruction(self) -> str:
        if self.safety.confirm_sensitive:
            rule = (
                "Before clicking final Send on a message/email, deleting files, or submitting a payment/order, "
                "prepare everything first, then call `ask_user` to ask for brief confirmation unless the user "
                "already explicitly confirmed in this conversation."
            )
        else:
            rule = (
                "Sensitive action confirmation is OFF; you may complete messaging tasks directly, "
                "but still never enter passwords, OTPs, or payment details."
            )
        return VISION_SYSTEM_PROMPT_TEMPLATE.format(safety_rule=rule)

    @staticmethod
    def _build_openai_tools() -> List[Dict[str, Any]]:
        all_schemas = list(TOOL_DECLARATIONS) + [ASK_USER_TOOL]
        return [
            {
                "type": "function",
                "function": {
                    "name": item["name"],
                    "description": item["description"],
                    "parameters": item["parameters"],
                },
            }
            for item in all_schemas
        ]

    @staticmethod
    def _valid_tool_names() -> set[str]:
        return {item["name"] for item in TOOL_DECLARATIONS} | {"ask_user"}

    def _call_model(self, jpeg_bytes: bytes, prompt_text: str) -> Dict[str, Any]:
        b64 = base64.b64encode(jpeg_bytes).decode("ascii")
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": self._build_system_instruction()},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt_text},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/jpeg;base64,{b64}"},
                        },
                    ],
                },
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
                f"NVIDIA model '{self.model}' is retired or unavailable (HTTP {response.status_code}). Click 'Fetch Live Models' to pick an active model."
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
        # Allow automatic failover to Gemini on retired/unavailable/rate-limited NVIDIA models.
        return (f"NVIDIA NIM error: {msg}", True)

    @staticmethod
    def _settle_delay(tool_name: str) -> float:
        if tool_name in {"open_app", "open_url"}:
            return 0.65
        if tool_name in {"focus_window", "hotkey"}:
            return 0.22
        if tool_name in {"click", "double_click", "right_click", "click_element", "drag", "scroll"}:
            return 0.16
        if tool_name in {"type_text", "press_key"}:
            return 0.10
        return 0.0

    @staticmethod
    def _format_elements_preview(elements: Any, limit: int = 8) -> str:
        if not isinstance(elements, list) or not elements:
            return ""
        parts: List[str] = []
        for el in elements[:limit]:
            if not isinstance(el, dict):
                continue
            name = str(el.get("name") or "").strip()
            ctype = str(el.get("control_type") or el.get("type") or "").strip()
            x = el.get("x")
            y = el.get("y")
            if x is not None and y is not None:
                parts.append(f"{name or '(unnamed)'} [{ctype}] @ ({x}, {y})")
            elif name:
                parts.append(f"{name} [{ctype}]")
        return "; ".join(parts)

    def run(
        self,
        user_goal: str,
        *,
        prior_context: str = "",
        max_steps: Optional[int] = None,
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

        limit = max(1, min(20, int(max_steps or self.MAX_STEPS)))
        action_history: List[str] = []

        for step in range(1, limit + 1):
            self.safety.check()

            frame = self.screen.capture(draw_grid=True)
            active_win = self.os_executor.controller.get_active_window().get("title", "") or "(none)"
            open_wins = [str(w["title"]) for w in self.os_executor.controller.list_windows(limit=12)]
            frame_kb = round(len(frame.jpeg_bytes) / 1024.0, 1)
            trace(
                "AI",
                "vision_step",
                f"Step {step} via NVIDIA NIM/{self.model} ({frame_kb} KB, active: {active_win})",
                level="info",
                meta={
                    "provider": "NVIDIA NIM",
                    "model": self.model,
                    "step": step,
                    "max_steps": limit,
                    "frame_kb": frame_kb,
                    "active_window": active_win,
                },
            )

            lines = [
                f"User goal: {user_goal}",
                f"Step: {step}/{limit}",
                f"Screen: {frame.screen_width}x{frame.screen_height} (0..1000 coordinate grid drawn on frame edges)",
                f"Active window: {active_win}",
                f"Open windows: {', '.join(open_wins) if open_wins else '(none)'}",
            ]
            if prior_context:
                lines.append(f"Previous conversation context:\n{prior_context}")
            if action_history:
                recent = "\n".join(f"- {item}" for item in action_history[-8:])
                lines.append(f"Actions already taken in this run:\n{recent}")
            lines.append("Look at the screenshot and either call the next tool(s) or reply directly if finished.")
            prompt_text = "\n".join(lines)

            t0 = time.perf_counter()
            try:
                data = self._call_model(frame.jpeg_bytes, prompt_text)
            except AbortRequested:
                raise
            except Exception as exc:
                latency_ms = int(round((time.perf_counter() - t0) * 1000))
                err_msg, is_transient = self._format_api_error(exc)
                trace(
                    "AI",
                    "vision_error",
                    f"Step {step} NVIDIA NIM/{self.model} failed ({latency_ms}ms): {exc}",
                    level="warn" if is_transient else "error",
                    meta={
                        "provider": "NVIDIA NIM",
                        "model": self.model,
                        "step": step,
                        "latency_ms": latency_ms,
                        "rate_limited": is_transient,
                    },
                )
                return VisionOutcome(
                    reply=err_msg,
                    steps_taken=step - 1,
                    history_summary="\n".join(action_history[-6:]),
                    rate_limited=is_transient,
                )

            latency_ms = int(round((time.perf_counter() - t0) * 1000))
            self.safety.check()
            calls, text = self._extract_calls_and_text(data)

            if not calls:
                final_reply = text or "Done."
                trace(
                    "AI",
                    "vision_step",
                    f"Step {step} NVIDIA NIM/{self.model} done ({latency_ms}ms): {final_reply[:140]}",
                    level="ok",
                    meta={
                        "provider": "NVIDIA NIM",
                        "model": self.model,
                        "step": step,
                        "latency_ms": latency_ms,
                        "tools": [],
                    },
                )
                return VisionOutcome(
                    reply=final_reply,
                    steps_taken=step - 1,
                    history_summary="\n".join(action_history[-6:]),
                )

            chosen_tools = [tool_name for tool_name, _ in calls[: self.MAX_CALLS_PER_STEP]]
            trace(
                "AI",
                "vision_step",
                f"Step {step} NVIDIA NIM/{self.model} ({latency_ms}ms) -> {', '.join(chosen_tools)}",
                level="ok",
                meta={
                    "provider": "NVIDIA NIM",
                    "model": self.model,
                    "step": step,
                    "latency_ms": latency_ms,
                    "tools": chosen_tools,
                },
            )

            for tool_name, args in calls[: self.MAX_CALLS_PER_STEP]:
                self.safety.check()

                if tool_name == "ask_user":
                    question = str(args.get("question", "")).strip() or "Could you confirm how you want me to proceed?"
                    action_history.append(f"Step {step}: asked user -> {question}")
                    return VisionOutcome(
                        reply=question,
                        needs_followup=True,
                        steps_taken=step,
                        history_summary="\n".join(action_history[-6:]),
                    )

                result = self.os_executor.execute(tool_name, args)
                if result.get("ok"):
                    summary = result.get("detail") or f"{tool_name} succeeded"
                    if tool_name == "list_windows":
                        summary = f"Listed {len(result.get('windows', []))} windows"
                    history_entry = f"Step {step}: {summary}"
                    if tool_name == "find_ui_elements":
                        preview = self._format_elements_preview(result.get("elements"))
                        if preview:
                            history_entry += f" -> {preview}"
                    focused = result.get("focused_element")
                    if isinstance(focused, dict) and (focused.get("name") or focused.get("control_type")):
                        f_name = str(focused.get("name") or "").strip()
                        f_type = str(focused.get("control_type") or "").strip()
                        history_entry += f" (focused: {f_name or '(unnamed)'} [{f_type}])"
                    action_history.append(history_entry)
                    self._emit_step(summary)
                else:
                    err = result.get("error", "action failed")
                    history_entry = f"Step {step}: {tool_name} FAILED ({err})"
                    avail = self._format_elements_preview(result.get("available_elements"), limit=6)
                    if avail:
                        history_entry += f" | available: {avail}"
                    action_history.append(history_entry)
                    self._emit_step(f"{tool_name} failed: {err}")
                    # Do not execute dependent calls after a failed action.
                    break

                delay = self._settle_delay(tool_name)
                if delay > 0:
                    self.safety.sleep_interruptible(delay)

        return VisionOutcome(
            reply="Stopped after reaching the step limit so I don't loop forever. Tell me if you want me to continue.",
            steps_taken=limit,
            history_summary="\n".join(action_history[-6:]),
        )
