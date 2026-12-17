"""Gemini Vision autonomous Windows PC-control loop (Observe -> Think -> Act -> Verify)."""

from dataclasses import dataclass
import time
from typing import Any, Callable, Dict, List, Optional

from backend import config
from backend.os_control import AbortRequested, OSExecutor, SafetyGuard, ScreenCapture, TOOL_DECLARATIONS
from backend.telemetry import trace

ASK_USER_TOOL: Dict[str, Any] = {
    "name": "ask_user",
    "description": (
        "Pause execution and ask the user a short, clear question in their language when you need "
        "clarification (e.g. which contact/file they mean) or explicit confirmation before an "
        "irreversible action (sending a message/email, deleting files, or making a payment)."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "question": {
                "type": "string",
                "description": "Short question for the user in the user's language.",
            },
        },
        "required": ["question"],
    },
}

VISION_SYSTEM_PROMPT_TEMPLATE = """You are FLUX, a fast autonomous Windows PC-control AI assistant (Skydive-style).
You see live screenshots of the user's primary Windows desktop and control the PC via function calls.

CORE RULES:
0. TARGET WINDOW: Resolve the user's intended application before acting. FLUX chat is not the task target. Use list_windows and focus_window when needed, then inspect a fresh screen. Scroll requires the exact target_window title and coordinates inside its intended content pane, not its toolbar or navigation sidebar. If pointer_target rejects an action, re-observe and choose the correct app/pane rather than repeating the same coordinates.
1. LANGUAGE & BREVITY: The user speaks English, Hindi, or Hinglish. Reply concisely in the user's language (1 short sentence) for low latency and ignore faint background noise or unclear murmurs.
2. COORDINATE GRID & PRECISION: Every screenshot has a normalized 0..1000 coordinate grid drawn along the edges (`100` to `900`), where (0, 0) is top-left and (1000, 1000) is bottom-right. Use the edge ticks/lines to pinpoint exact (x, y) centers when clicking by coordinates.
3. UI AUTOMATION FIRST & FAST BATCHED EXECUTION:
   - Prefer `click_element(query)` or `find_ui_elements(query)` FIRST whenever clicking a named button, search box, tab, link, or input field in ANY app (Chrome, YouTube, WhatsApp, Spotify, VS Code, Notepad, Settings) instead of guessing raw (x, y) coordinates. Fall back to grid-guided `click(x, y)` only if UI Automation does not list the target (e.g., canvas, video player, or custom icon).
   - Prefer fast, reliable tools and universal shortcuts: `open_app` to launch apps, `open_url` for websites, `focus_window` to switch to an open app, `/` (`press_key("/")`) on YouTube to focus the search bar instantly, `Ctrl+L` (`hotkey(["ctrl", "l"])`) in browsers for the address bar, and `Ctrl+F` (`hotkey(["ctrl", "f"])`) to find text on the page.
   - After a click, app launch, or window change, observe the fresh screenshot and confirm the target and focus before dependent actions. Do not batch typing after an unverified click or app launch. If matching elements are ambiguous, inspect the candidates and choose using their labels and screen position; ask the user if the intended target remains unclear.
   - Do NOT call `wait(5)` unnecessarily; only call `wait(1)` or `wait(2)` if the screen is visibly blank or loading.
   - NEVER claim a task is complete until you verify it visually on the latest screenshot.
   - NEVER use `click` or `type_text` to reply to the user inside the FLUX chat window — your final text reply is ALREADY displayed automatically in FLUX chat!
   - NEVER click empty corners like (0, 0) or (1, 1). Only click real, clearly visible UI buttons/inputs in target apps.
   - If the user is just greeting you or asking a question (even about what is on the screen, e.g. "mere screen par kya hai", "explain this error"), answer directly in text WITHOUT calling any tools.
4. SAFETY & CONFIRMATION:
   - {safety_rule}
   - Never enter passwords, OTPs, banking PINs, or payment card details autonomously.
5. COMPLETION: Once verified on screen, stop calling tools and give a brief confirmation in the user's language."""


@dataclass(frozen=True)
class VisionOutcome:
    reply: str
    needs_followup: bool = False
    steps_taken: int = 0
    history_summary: str = ""
    rate_limited: bool = False


class GeminiVisionAgent:
    """Runs an Observe -> Think -> Act -> Verify loop powered by Gemini multimodal function calling."""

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

    def _build_tools(self) -> List[Any]:
        from google.genai import types

        all_schemas = list(TOOL_DECLARATIONS) + [ASK_USER_TOOL]
        declarations = [
            types.FunctionDeclaration(
                name=item["name"],
                description=item["description"],
                parameters_json_schema=item["parameters"],
            )
            for item in all_schemas
        ]
        return [types.Tool(function_declarations=declarations)]

    def _call_model(self, jpeg_bytes: bytes, prompt_text: str) -> Any:
        from google.genai import types

        client = self._get_client()
        cfg = types.GenerateContentConfig(
            system_instruction=self._build_system_instruction(),
            tools=self._build_tools(),
            temperature=0.1,
        )
        contents = [
            types.Part.from_bytes(data=jpeg_bytes, mime_type="image/jpeg"),
            prompt_text,
        ]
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
        if any(tok in lowered for tok in ("429", "503", "502", "504", "resource_exhausted", "quota", "rate limit", "unavailable", "high demand", "overloaded")):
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
                "Gemini API key is not configured.",
                level="error",
                meta={"provider": "Gemini", "model": self.model},
            )
            return VisionOutcome(
                reply="Gemini API key is not configured. Open Settings -> Backend API Settings and enter GEMINI_API_KEY."
            )

        limit = max(1, min(20, int(max_steps or self.MAX_STEPS)))
        action_history: List[str] = []

        for step in range(1, limit + 1):
            self.safety.check()

            # 1. Observe fresh grid-annotated screen & window context
            frame = self.screen.capture(draw_grid=True)
            active_win = self.os_executor.controller.get_active_window().get("title", "") or "(none)"
            open_wins = [str(w["title"]) for w in self.os_executor.controller.list_windows(limit=12)]
            frame_kb = round(len(frame.jpeg_bytes) / 1024.0, 1)
            trace(
                "AI",
                "vision_step",
                f"Step {step} via Gemini/{self.model} ({frame_kb} KB, active: {active_win})",
                level="info",
                meta={
                    "provider": "Gemini",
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

            # 2. Think via Gemini Vision
            t0 = time.perf_counter()
            try:
                response = self._call_model(frame.jpeg_bytes, prompt_text)
            except AbortRequested:
                raise
            except Exception as exc:
                latency_ms = int(round((time.perf_counter() - t0) * 1000))
                err_msg, is_rate_limited = self._format_api_error(exc, self.model)
                trace(
                    "AI",
                    "vision_error",
                    f"Step {step} Gemini/{self.model} failed ({latency_ms}ms): {exc}",
                    level="warn" if is_rate_limited else "error",
                    meta={
                        "provider": "Gemini",
                        "model": self.model,
                        "step": step,
                        "latency_ms": latency_ms,
                        "rate_limited": is_rate_limited,
                    },
                )
                return VisionOutcome(
                    reply=err_msg,
                    steps_taken=step - 1,
                    history_summary="\n".join(action_history[-6:]),
                    rate_limited=is_rate_limited,
                )

            latency_ms = int(round((time.perf_counter() - t0) * 1000))
            self.safety.check()
            calls, text = self._extract_calls_and_text(response)

            # 3. No tool calls -> done!
            if not calls:
                final_reply = text or "Done."
                trace(
                    "AI",
                    "vision_step",
                    f"Step {step} Gemini/{self.model} done ({latency_ms}ms): {final_reply[:140]}",
                    level="ok",
                    meta={
                        "provider": "Gemini",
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
                f"Step {step} Gemini/{self.model} ({latency_ms}ms) -> {', '.join(chosen_tools)}",
                level="ok",
                meta={
                    "provider": "Gemini",
                    "model": self.model,
                    "step": step,
                    "latency_ms": latency_ms,
                    "tools": chosen_tools,
                },
            )

            # 4. Act via validated OSExecutor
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
                    self._emit_step(f"{summary}")
                else:
                    err = result.get("error", "action failed")
                    history_entry = f"Step {step}: {tool_name} FAILED ({err})"
                    avail = self._format_elements_preview(result.get("available_elements"), limit=6)
                    if avail:
                        history_entry += f" | available: {avail}"
                    action_history.append(history_entry)
                    self._emit_step(f"{tool_name} failed: {err}")
                    # Later calls may depend on this action, including typing after a click.
                    # Re-observe instead of executing the remainder of a stale batch.
                    break

                delay = self._settle_delay(tool_name)
                if delay > 0:
                    self.safety.sleep_interruptible(delay)

        return VisionOutcome(
            reply="Stopped after reaching the step limit so I don't loop forever. Tell me if you want me to continue.",
            steps_taken=limit,
            history_summary="\n".join(action_history[-6:]),
        )
