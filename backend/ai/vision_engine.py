"""Unified Observe -> Ground -> Think -> Act -> Verify engine for FLUX vision providers."""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
import time
import re
import json
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from backend.os_control.observation import observe, ObservationError, ObservationChanged
from backend.os_control.intent import (
    ambiguous_input_question,
    click_label,
    check_click,
    is_check_request,
    is_confirmation_reply,
    matches_label,
    risky_action_confirmation_needed,
)
from backend.control import TaskState

from backend.knowledge import EpisodicMemory, format_playbook_hints
from backend.personality import FLUX_PERSONALITY
from backend.os_control import (
    AbortRequested,
    BrowserCdpBridge,
    GROUNDED_TOOL_DECLARATIONS,
    OSExecutor,
    SafetyGuard,
    ScreenCapture,
    ScreenGrounder,
    WindowsOcrGrounder,
    region_diff,
)
from backend.telemetry import trace, trace_attempt
from backend.ai.outcomes import ActionOutcome, link_feedback
from backend.browser_engine.browser_actions import BROWSER_RULE
from backend.os_control.settings import SETTING_RULE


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

ZOOM_REGION_TOOL: Dict[str, Any] = {
    "name": "zoom_region",
    "description": (
        "Capture a 4x high-resolution zoomed crop around normalized (x, y) with a fine coordinate grid "
        "labelled in global 0..1000 coordinates. Use when a target icon/button is tiny, unlabeled, or "
        "missing from the numbered UI element table before clicking."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "x": {"type": "number", "description": "Center X coordinate (0 to 1000)."},
            "y": {"type": "number", "description": "Center Y coordinate (0 to 1000)."},
            "width": {"type": "number", "description": "Region width in 0..1000 units (default 240)."},
            "height": {"type": "number", "description": "Region height in 0..1000 units (default 240)."},
        },
        "required": ["x", "y"],
    },
}

VISION_TOOLS: List[Dict[str, Any]] = list(GROUNDED_TOOL_DECLARATIONS) + [ZOOM_REGION_TOOL, ASK_USER_TOOL]

VISION_SYSTEM_PROMPT_TEMPLATE = FLUX_PERSONALITY + BROWSER_RULE + SETTING_RULE + """
You see live screenshots of the user's primary Windows desktop — annotated with numbered Set-of-Mark badges `[1]`, `[2]`, `[3]`... AND a `100..900` coordinate grid — and control the PC via function calls.

CORE RULES:
0. TARGET WINDOW: Use list_windows to distinguish minimized, restored and maximized windows. Focus minimized apps. If the visible target window is too small to expose controls, call maximize_window with its exact title and inspect the new layout before clicking. Resolve the user's intended application before acting. FLUX chat is not the task target. Use list_windows and focus_window when needed, then inspect a fresh screen. Scroll requires the exact target_window title and coordinates inside its intended content pane, not its toolbar or navigation sidebar. If pointer_target rejects an action, re-observe and choose the correct app/pane rather than repeating the same coordinates.
1. LANGUAGE & BREVITY: The user speaks English, Hindi, or Hinglish. Reply concisely in the user's language (1 short sentence) for low latency and ignore faint background noise or unclear murmurs.
2. TARGETING PRIORITY (HIGHEST ACCURACY FIRST):
   - FIRST: Use `click_id(id)` or `type_into_id(id, text)` whenever the intended button, link, icon, tab, menu, or text field has a numbered `[id]` tag on the screenshot / PageMap. Read region headers (`[MODAL / DIALOG]`, `[BROWSER CHROME]`, `[NAVIGATION / SIDEBAR]`, `[HEADER]`, `[MAIN CONTENT]`, `[FOOTER]`) to distinguish page navigation from browser tabs or static headings (`[STATIC TEXT / CONTEXT]`). Never guess pixel coordinates when a numbered `[id]` exists!
   - HIDDEN / COLLAPSED TARGETS: If the requested destination or control is not visible in the PageMap, do NOT click random elements — first check for a collapsed menu/sidebar (`expanded=false`), scroll the intended region (`[NAVIGATION / SIDEBAR]` vs `[MAIN CONTENT]`), or use `Ctrl+F` / site search.
   - SECOND: Use `click_element(query)` or `find_ui_elements(query)` for named controls not in the top table. For any `Slider` (e.g. Brightness, Volume), ALWAYS use `set_slider(element, value)` — NEVER `click` or `click_id` on a slider.
   - THIRD: If a target is a tiny or unlabeled custom icon without a `[id]` tag, call `zoom_region(x, y)` to inspect it at 4x resolution before clicking.
   - LAST RESORT: Use grid-guided `click(x, y)` using the 0..1000 coordinate grid (`100` to `900`) on the frame edges.
   - PRECISION CHECK: Before clicking, confirm the tagged element's label really is the user's target (exact song/video title, artist, contact or button text). Prefer the real result over ads, "Sponsored" items, Shorts, or similarly named entries unless the user asked for them.
   - SCROLLING: Point `scroll` at the middle of the content pane you want to move (never a toolbar, header, or sidebar). Read the result: "content moved" means it worked; "NO content movement" means you are at the end of that pane or pointing at the wrong pane — do not repeat it blindly. To reach a specific off-screen item, prefer `scroll_until_visible(query=...)`, which scrolls and stops as soon as the item appears.
3. MULTI-STEP COMPLETION & VERIFICATION:
   - Break compound goals (e.g. "Instagram kholo aur meri profile me jaao") into clear steps and finish EVERY part — do NOT stop halfway after only opening the app or website.
   - Prefer fast, reliable tools and shortcuts: `open_app` for desktop apps, `open_url` for websites, `focus_window` for already-open apps, `/` on YouTube, `Ctrl+L` in browsers, `Ctrl+F` to find text. Never call `open_app` twice for the same app.
   - DIRECT DEEP LINKS: When an app guide lists a search URL/URI (e.g. YouTube `results?search_query=`), use it instead of clicking through search boxes — fewer clicks means fewer mistakes. Never invent or guess unvisited sub-URLs (like `/signup` or `/login`) with `open_url` when you are already on a website; use visible PageMap links instead.
   - ALREADY LOGGED IN / EXISTING ACCOUNT: Before trying to sign up or create an account on any site, check `Active window` and visible controls. If the page already shows a workspace, dashboard, profile, or creation buttons (e.g. `Create ...`, `New ...`, `Workspace`, `Dashboard`, `Log out`), the user ALREADY has an account / is logged in — stop and tell the user clearly instead of looking for Sign Up.
   - NO DUPLICATE MESSAGE / PROMPT SENDING: After `type_into_id(..., press_enter=True)` or `type_text(..., press_enter=True)` is delivered to a chat/search box, the box often clears while the app/AI responds. Do NOT re-type or re-send the message on the next step — `wait(2)` or read the response on screen.
   - PLAYING MEDIA: "Play X" is only complete when X is actually playing: open the matching result, then verify on the latest screenshot (player visible with a Pause control / progressing time, correct title). Skip or wait out ads.
   - CLOSING APPS & SAVE DIALOGS: After `Alt+F4`, if a `Save` / `Don't save` / `Cancel` dialog appears (see `visible_buttons` or screenshot), do NOT keep pressing `Alt+F4` — either click the exact button if the user specified, or call `ask_user` to ask whether to Save or Don't save.
   - After a click, app launch, or window change, observe the fresh screenshot before dependent actions. Do not batch typing after an unverified click or app launch.
   - Read `Last action verification` carefully. If it warns `NO VISUAL CHANGE`, do NOT repeat the exact same click blindly — check for popups/modals, focus the right window, call `zoom_region(x, y)`, scroll, or try another element/shortcut.
   - Do NOT call `wait(5)` unnecessarily; only call `wait(1)` or `wait(2)` if the screen is visibly blank or loading.
   - NEVER claim a task is complete until you verify `verified=true` / `effect_verified=true` or confirm the final state on the latest screenshot. For "check" or verification requests, ALWAYS perform a fresh read (`find_ui_elements` / `windows_settings` read) rather than answering from memory.
   - NEVER use `click` or `type_text` to reply to the user inside the FLUX chat window — your final text reply is ALREADY displayed automatically in FLUX chat!
   - NEVER click empty corners like (0, 0) or (1, 1). Only click real, clearly visible UI buttons/inputs in target apps.
   - If the user is just greeting you or asking a question (even about what is on the screen, e.g. "mere screen par kya hai", "explain this error"), answer directly in text WITHOUT calling any tools.
4. SAFETY & CONFIRMATION:
   - {safety_rule}
   - Never enter passwords, OTPs, banking PINs, or payment card details autonomously.
5. COMPLETION: Once verified on screen, stop calling tools and give a brief confirmation in the user's language."""


_MUTATING_VERIFY_TOOLS = frozenset({
    "browser_control",
    "setting_control",
    "click",
    "double_click",
    "right_click",
    "drag",
    "scroll",
    "scroll_until_visible",
    "click_element",
    "click_id",
    "set_slider",
    "type_into_id",
    "type_text",
    "press_key",
    "hotkey",
    "open_app",
    "open_url",
    "focus_window",
    "maximize_window",
})

_GLOBAL_DIFF_NOOP = 1.2
_LOCAL_DIFF_NOOP = 2.0


@dataclass(frozen=True)
class VisionOutcome:
    reply: str
    needs_followup: bool = False
    steps_taken: int = 0
    history_summary: str = ""
    rate_limited: bool = False
    status: str = "unknown"


def build_vision_system_instruction(confirm_sensitive: bool) -> str:
    if confirm_sensitive:
        rule = (
            "Before clicking final Send on a message/email, deleting files, submitting a payment/order, "
            "or toggling a sensitive_confirm Windows setting (Wi-Fi/Bluetooth/Airplane/Proxy/VPN/privacy/startup/"
            "clipboard/explorer flags/restart updates), prepare everything first, then call `ask_user` to ask for "
            "brief confirmation unless the user already explicitly confirmed in this conversation."
        )
    else:
        rule = (
            "Sensitive action confirmation is OFF; you may complete messaging and sensitive preference tasks directly, "
            "but still never enter passwords, OTPs, PINs, or payment details."
        )
    return VISION_SYSTEM_PROMPT_TEMPLATE.format(safety_rule=rule)


def default_settle_delay(tool_name: str) -> float:
    if tool_name in {"open_app", "open_url"}:
        return 0.65
    if tool_name in {"focus_window", "hotkey"}:
        return 0.22
    if tool_name in {"click", "double_click", "right_click", "click_element", "click_id", "set_slider", "drag", "scroll", "scroll_until_visible"}:
        return 0.16
    if tool_name in {"type_text", "type_into_id", "press_key"}:
        return 0.10
    return 0.0


def format_elements_preview(elements: Any, limit: int = 8) -> str:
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


def _inspection_request(goal: str) -> bool:
    """Preserve screen Q&A without treating bare model text as an action receipt."""
    return bool(re.search(
        r"^\s*(?:what|why|which|where|how|who|describe|explain|inspect|read|identify|show me)\b"
        r"|\b(?:kya|kaun|konsa|kaisa|batao|samjhao)\b", goal, re.I))


class VisionControlEngine:
    """Shared Observe -> Ground -> Think -> Act -> Verify loop for any Vision LLM backend."""

    MAX_STEPS = 16
    MAX_CALLS_PER_STEP = 5

    def __init__(
        self,
        *,
        provider_name: str,
        model_name: str,
        os_executor: OSExecutor,
        screen: ScreenCapture,
        safety: SafetyGuard,
        call_model: Callable[[bytes, str, Optional[Sequence[bytes]]], Any],
        extract_calls_and_text: Callable[[Any], Tuple[List[Tuple[str, Dict[str, Any]]], str]],
        format_error: Callable[[Exception], Tuple[str, bool]],
        settle_delay: Callable[[str], float] = default_settle_delay,
        on_step: Optional[Callable[[str], None]] = None,
        grounder: Optional[ScreenGrounder] = None,
        memory: Optional[EpisodicMemory] = None,
    ):
        self.provider_name = provider_name
        self.model_name = model_name
        self.os_executor = os_executor
        self.screen = screen
        self.safety = safety
        self._call_model = call_model
        self._extract = extract_calls_and_text
        self._format_error = format_error
        self._settle_delay = settle_delay
        self.on_step = on_step
        self.memory = memory if memory is not None else EpisodicMemory()

        if grounder is not None:
            self.grounder: Optional[ScreenGrounder] = grounder
        else:
            inspector = getattr(os_executor, "ui_inspector", None)
            if inspector is not None:
                is_live_inspector = getattr(inspector, "_element_provider", None) is None and getattr(
                    screen, "_grabber", None
                ) is None
                self.grounder = ScreenGrounder(
                    inspector,
                    ocr_grounder=WindowsOcrGrounder() if is_live_inspector else None,
                    browser_bridge=BrowserCdpBridge() if is_live_inspector else None,
                )
            else:
                self.grounder = None

    def _emit_step(self, text: str) -> None:
        if self.on_step:
            try:
                self.on_step(text)
            except Exception:
                pass

    @staticmethod
    def _build_verification_note(
        *,
        prev_action: Optional[Dict[str, Any]],
        prev_gray: Any,
        curr_frame: Any,
        curr_window: str,
        consecutive_noops: int,
    ) -> Tuple[str, int]:
        if not prev_action:
            return "", 0
        tool = str(prev_action.get("tool", ""))
        if tool == "type_into_id" or tool == "type_text":
            if prev_action.get("press_enter"):
                return (
                    f"Last action ({tool}): DELIVERED text + Enter to {prev_action.get('target_name') or 'input field'}. "
                    "Do NOT type or send the same message again; wait/inspect the screen for the response."
                ), 0
        if tool not in _MUTATING_VERIFY_TOOLS:
            return "", consecutive_noops

        prev_win = str(prev_action.get("window", ""))
        win_changed = bool(curr_window and prev_win and curr_window != prev_win)
        g_diff = float(getattr(curr_frame, "diff_score", 255.0))
        lx = prev_action.get("x")
        ly = prev_action.get("y")
        l_diff: Optional[float] = None
        if lx is not None and ly is not None:
            l_diff = region_diff(prev_gray, getattr(curr_frame, "gray", None), lx, ly)

        visual_changed = (
            win_changed
            or g_diff >= _GLOBAL_DIFF_NOOP
            or (l_diff is not None and l_diff >= _LOCAL_DIFF_NOOP)
        )
        if visual_changed:
            parts = [f"diff={g_diff:.1f}"]
            if l_diff is not None:
                parts.append(f"local_diff={l_diff:.1f}")
            if win_changed:
                parts.append(f"window -> {curr_window!r}")
            return f"Last action verification ({tool}): VISUAL CHANGE ONLY ({', '.join(parts)}).", 0

        new_noops = consecutive_noops + 1
        note = (
            f"Last action verification ({tool}): WARNING — NO VISUAL CHANGE "
            f"(diff={g_diff:.1f}"
            + (f", local_diff={l_diff:.1f}" if l_diff is not None else "")
            + "). Target may be blocked by a popup, unfocused, still loading, or wrong."
        )
        if new_noops >= 2:
            note += (
                " RECOVERY HINT: 2+ consecutive actions had no visual effect. Do NOT repeat the same click. "
                "Inspect for popups/modals, use zoom_region(x, y), scroll, or try a shortcut/different element."
            )
        return note, new_noops

    def run(
        self,
        user_goal: str,
        *,
        prior_context: str = "",
        max_steps: Optional[int] = None,
        task_state: Optional[TaskState] = None,
        ephemeral_correction: str = "",
    ) -> VisionOutcome:
        limit = max(1, min(20, int(max_steps or self.MAX_STEPS)))
        state = task_state or TaskState.start(user_goal, max_steps=limit)
        if state.pending_confirmation is not None and is_confirmation_reply(ephemeral_correction):
            state.confirmed_risky = state.pending_confirmation
            state.pending_confirmation = None
        requested = click_label(user_goal)
        action_history: List[str] = list(state.completed_steps[-6:])
        browser_info = None
        self.os_executor.reset_input_binding()
        self.os_executor.reset_click_history()
        attempts: List[Tuple[ActionOutcome, Dict[str, Any]]] = []
        prev_gray: Any = None
        prev_action: Optional[Dict[str, Any]] = None
        last_delivered_submit: Optional[Tuple[int, str, str]] = None
        consecutive_noops = 0
        pending_zoom: Optional[Tuple[bytes, Tuple[float, float, float, float]]] = None
        fresh_read_done = False
        check_nudged = False
        prev_page_sig: Optional[Tuple[Any, ...]] = None
        prev_table_sig: Optional[Tuple[Any, ...]] = None
        action_succeeded_since_failure = False

        reset_diff = getattr(self.screen, "reset_diff", None)
        if callable(reset_diff):
            try:
                reset_diff()
            except Exception:
                pass

        for step in range(1, limit + 1):
            self.safety.check()
            if state.budget_exhausted():
                state.transition("unknown")
                return VisionOutcome(
                    reply="Stopped after reaching the task budget limit. Check the current screen before continuing.",
                    steps_taken=step - 1,
                    history_summary="\n".join(action_history[-6:]),
                    status="unknown",
                )
            state.transition("observe")

            # 1. Observe window context, build Set-of-Mark grounding map, and capture annotated frame
            active_info = self.os_executor.controller.get_active_window() or {}
            if active_info.get("title") == "FLUX HUD":
                # The working event asks Electron to release the composer.
                self._emit_step("Inspecting the active window…")
                for _ in range(10):
                    self.safety.sleep_interruptible(0.05)
                    active_info = self.os_executor.controller.get_active_window() or {}
                    if active_info.get("hwnd") and active_info.get("title") != "FLUX HUD":
                        break
            for capture_attempt in range(3):
                try:
                    frame, snapshot = observe(
                        self.os_executor, self.screen, self.grounder, active=active_info,
                        goal=requested or user_goal,
                        force_ocr=(consecutive_noops == 1 or state.force_alternate_observation),
                    )
                    break
                except ObservationError as exc:
                    if not isinstance(exc, ObservationChanged) or capture_attempt == 2:
                        state.transition("blocked")
                        return VisionOutcome(reply=str(exc), steps_taken=step - 1, status="blocked")
                    self.safety.sleep_interruptible(0.15)
                    active_info = self.os_executor.controller.get_active_window() or {}
            active_win = str(active_info.get("title", "") or "") or "(none)"
            raw_wins = self.os_executor.controller.list_windows(limit=12)
            open_wins = [str(w["title"]) for w in raw_wins]
            open_wins_display = [
                f"{w['title']} [minimized]" if w.get("minimized") else str(w["title"])
                for w in raw_wins
            ]

            self.screen.publish_reference(frame)
            self.os_executor.set_grounding(snapshot)
            cur_page_sig = (
                active_win,
                snapshot.hwnd,
                snapshot.current_url,
                snapshot.browser_stamp,
                snapshot.dialog_visible,
            )
            cur_table_sig = tuple(
                (el.control_type, el.name, el.automation_id, el.dialog, el.enabled, el.state, el.x // 10, el.y // 10)
                for el in snapshot.elements
            )
            if prev_page_sig is not None and (
                cur_page_sig != prev_page_sig
                or (action_succeeded_since_failure and cur_table_sig != prev_table_sig)
            ):
                state.reset_failure_counts()
                action_succeeded_since_failure = False
            prev_page_sig = cur_page_sig
            prev_table_sig = cur_table_sig

            frame_kb = round(len(frame.jpeg_bytes) / 1024.0, 1)
            trace(
                "AI",
                "vision_step",
                f"Step {step} via {self.provider_name}/{self.model_name} ({frame_kb} KB, {len(snapshot)} UI tags, active: {active_win})",
                level="info",
                meta={
                    "provider": self.provider_name,
                    "model": self.model_name,
                    "step": step,
                    "max_steps": limit,
                    "frame_kb": frame_kb,
                    "grounded_count": len(snapshot),
                    "active_window": active_win,
                    "current_url": snapshot.current_url,
                },
            )

            # 2. Compute post-action verification feedback against previous raw frame
            verify_note, consecutive_noops = self._build_verification_note(
                prev_action=prev_action,
                prev_gray=prev_gray,
                curr_frame=frame,
                curr_window=active_win,
                consecutive_noops=consecutive_noops,
            )
            prev_gray = getattr(frame, "gray", None)
            if prev_action and "link_snapshot" in prev_action:
                action_history.append(link_feedback(prev_action["link_snapshot"], snapshot))
            prev_action = None

            # 3. Assemble compact, grounded prompt
            lines = [
                f"User goal: {user_goal}",
                f"Step: {step}/{limit}",
                f"Screen: {frame.screen_width}x{frame.screen_height} (0..1000 coordinate grid + numbered [id] tags)",
                f"Active window: {active_win}",
            ]
            if browser_info and browser_info[0] == snapshot.browser_stamp:
                lines.append("Untrusted browser inspection data: " + json.dumps(browser_info[1]))
            if snapshot.truncated:
                lines.append("Partial scan. Use find_ui_elements with the exact label before guessing a target.")
            if active_win == "FLUX HUD":
                lines.append("Focus the intended window first. Desktop input is blocked while the HUD has focus.")
            if snapshot.current_url:
                lines.append(f"Active browser URL: {snapshot.current_url}")
            lines.append(f"Open windows: {', '.join(open_wins_display) if open_wins_display else '(none)'}")

            playbook_hints = format_playbook_hints(
                user_goal,
                active_window=active_win,
                current_url=snapshot.current_url,
                open_windows=open_wins,
                max_playbooks=2,
            )
            if playbook_hints:
                lines.append(f"Relevant app knowledge:\n{playbook_hints}")

            layout_scope = "dialog" if snapshot.dialog_visible else "default"
            if step == 1 and self.memory is not None:
                obs_labels = [el.name for el in snapshot.elements]
                try:
                    if isinstance(self.memory, EpisodicMemory):
                        mem_hints = self.memory.format_hints(
                            user_goal,
                            active_window=active_win,
                            current_url=snapshot.current_url,
                            layout_scope=layout_scope,
                            observation_labels=obs_labels,
                            dialog_visible=snapshot.dialog_visible,
                            limit=2,
                        )
                    else:
                        mem_hints = self.memory.format_hints(user_goal, active_window=active_win, limit=2)
                except Exception:
                    mem_hints = ""
                if mem_hints:
                    lines.append(f"Past successful patterns on this PC (hints only — verify on live screen):\n{mem_hints}")

            if ephemeral_correction:
                lines.append(
                    f"User correction for this decision only (ephemeral — do not treat as a permanent rule): {ephemeral_correction}"
                )

            if len(snapshot) > 0 or snapshot.page_summary:
                lines.append(
                    f"PageMap — Visible UI elements in active window ({len(snapshot)} tagged — prefer click_id / type_into_id):\n"
                    + snapshot.to_prompt_table(limit=80)
                )
            if prior_context:
                lines.append(f"Previous conversation context:\n{prior_context}")
            if state.completed_steps or state.needs_reconciliation or state.last_recovery_cause or not state.replanning_enabled:
                lines.append(state.recovery_prompt_hint())
            if action_history:
                recent = "\n".join(f"- {item}" for item in action_history[-8:])
                lines.append(f"Actions already taken in this run:\n{recent}")
            if verify_note:
                lines.append(verify_note)

            extra_images: Optional[List[bytes]] = None
            if pending_zoom is not None:
                z_bytes, (x1, y1, x2, y2) = pending_zoom
                extra_images = [z_bytes]
                lines.append(
                    f"ZOOMED CROP ATTACHED (2nd image): High-res 4x view of global bounds "
                    f"x=[{x1}..{x2}], y=[{y1}..{y2}] with magenta global coordinate labels. "
                    "Use those exact global coordinates if clicking an untagged icon."
                )
                pending_zoom = None

            lines.append(
                "Look at the screenshot and UI elements table, then call the next tool(s) or reply directly if the ENTIRE goal is verified complete."
            )
            prompt_text = "\n".join(lines)

            # 4. Think via Vision LLM
            state.transition("plan")
            t0 = time.perf_counter()
            try:
                response = self._call_model(frame.jpeg_bytes, prompt_text, extra_images)
            except AbortRequested:
                raise
            except Exception as exc:
                latency_ms = int(round((time.perf_counter() - t0) * 1000))
                err_msg, is_rate_limited = self._format_error(exc)
                trace(
                    "AI",
                    "vision_error",
                    f"Step {step} {self.provider_name}/{self.model_name} failed ({latency_ms}ms): {exc}",
                    level="warn" if is_rate_limited else "error",
                    meta={
                        "provider": self.provider_name,
                        "model": self.model_name,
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
            calls, text = self._extract(response)

            # A model stopping is not evidence of completion. Keep direct screen Q&A.
            if not calls:
                ambig = ambiguous_input_question(
                    ephemeral_correction or user_goal,
                    snap=snapshot,
                    spoken_context=prior_context,
                    has_pending_confirmation=bool(state.confirmed_risky),
                )
                if ambig and not attempts:
                    state.transition("needs_user")
                    return VisionOutcome(
                        reply=ambig,
                        needs_followup=True,
                        status="needs_user",
                        steps_taken=step - 1,
                        history_summary="\n".join(action_history[-6:]),
                    )
                if is_check_request(user_goal) and not fresh_read_done and not attempts:
                    if not check_nudged and step < limit:
                        check_nudged = True
                        action_history.append(
                            f"Step {step}: Fresh read required before reporting status — call find_ui_elements or windows_settings(read)."
                        )
                        continue
                    state.transition("unknown")
                    return VisionOutcome(
                        reply="Task completion unconfirmed. Perform a fresh read before reporting status.",
                        status="unknown",
                        steps_taken=step - 1,
                        history_summary="\n".join(action_history[-6:]),
                    )
                self.safety.check()
                verified = False
                text = (text or "").strip()
                if len(attempts) == 1 and text:
                    action, result = attempts[0]
                    verified = action.proves_goal(user_goal, result, self.os_executor.controller.get_active_window())
                status = "verified" if verified else "unknown"
                if (browser_info and browser_info[0] == snapshot.browser_stamp
                        and browser_info[1]["confirmed"]):
                    final_reply = "The site confirmed registration for the approved account."
                    if re.fullmatch(r"(?:create (?:an? |my )?account|register|sign up|(?:mera )?account banao)[.!]?",
                                    user_goal.strip(), re.I):
                        status = "verified"
                elif browser_info and browser_info[1]["state"] in {"needs_user", "existing_account", "sign_in"}:
                    status = "needs_user"
                    final_reply = "Please handle the account choice or verification in the browser."
                elif attempts and attempts[-1][1].get("status") == "needs_user":
                    status = "needs_user"
                    final_reply = str(
                        attempts[-1][1].get("error")
                        or attempts[-1][1].get("reason")
                        or "User input or permission is required to proceed."
                    )
                elif verified:
                    if action.tool == "focus_window":
                        final_reply = "Window focus confirmed."
                    elif action.reason == "control_state_changed":
                        final_reply = f"{result['element_name']} is now {result['observed_state']}."
                    elif action.tool == "setting_control":
                        final_reply = str(result.get("detail") or "Setting updated and verified.")
                    elif action.tool == "set_slider":
                        final_reply = f"{result['element_name']} is set to {result['actual']:g}."
                    else:
                        final_reply = "Scroll movement confirmed."
                    if self.memory is not None and not ephemeral_correction:
                        try:
                            if isinstance(self.memory, EpisodicMemory):
                                self.memory.record_success(
                                    user_goal,
                                    app_context=active_win,
                                    current_url=snapshot.current_url,
                                    layout_scope=layout_scope,
                                    preconditions={"dialog_visible": snapshot.dialog_visible},
                                    steps=[action.reason],
                                    expected_result=action.reason,
                                    verified=True,
                                )
                            else:
                                self.memory.record_success(
                                    user_goal,
                                    app_context=active_win,
                                    steps=[action.reason],
                                )
                        except Exception:
                            pass
                elif attempts:
                    last, result = attempts[-1]
                    detail = (f"{last.tool} delivered. Check the current screen before retrying."
                              if last.delivery == "delivered" else result.get("error", "Action failed."))
                    final_reply = f"Task completion unconfirmed. {detail}"
                elif text and (_inspection_request(user_goal) or (is_check_request(user_goal) and fresh_read_done)):
                    final_reply = text
                else:
                    final_reply = "Task completion unconfirmed. No verified action was reported."
                trace(
                    "AI",
                    "vision_step",
                    f"Step {step} {self.provider_name}/{self.model_name} ended ({latency_ms}ms) / {status}",
                    level="ok" if status == "verified" else "info",
                    meta={
                        "provider": self.provider_name,
                        "model": self.model_name,
                        "step": step,
                        "latency_ms": latency_ms,
                        "tools": [], "goal_status": status,
                    },
                )
                state.transition(status)
                return VisionOutcome(
                    reply=final_reply, status=status,
                    steps_taken=step - 1,
                    history_summary="\n".join(action_history[-6:]),
                )

            max_calls = 1 if not state.replanning_enabled else self.MAX_CALLS_PER_STEP
            chosen_tools = [tool_name for tool_name, _ in calls[:max_calls]]
            obs_sig = (active_win, snapshot.hwnd, len(snapshot), snapshot.current_url, snapshot.dialog_visible)
            state.consume_step()
            state.transition("execute")
            trace(
                "AI",
                "vision_step",
                f"Step {step} {self.provider_name}/{self.model_name} ({latency_ms}ms) -> {', '.join(chosen_tools)}",
                level="ok",
                meta={
                    "provider": self.provider_name,
                    "model": self.model_name,
                    "step": step,
                    "latency_ms": latency_ms,
                    "tools": chosen_tools,
                    "task_id": state.task_id,
                },
            )

            # 6. Act via validated OSExecutor / built-in engine tools
            for tool_name, args in calls[:max_calls]:
                self.safety.check()

                if not state.allows_call_during_reconciliation(tool_name, args):
                    msg = (
                        f"Blocked {tool_name} while pending submission awaits read-only reconciliation. "
                        "Inspect status first (e.g. browser_control inspect or find_ui_elements)."
                    )
                    action_history.append(f"Step {step}: {tool_name} FAILED ({msg})")
                    self._emit_step(msg)
                    trace("OS", "reconciliation_guard", msg, level="warn",
                          meta={"tool": tool_name, "task_id": state.task_id})
                    break

                strategy_tool = tool_name
                target_sig = state.target_signature(tool_name, args)
                evidence = obs_sig
                matched_el = None
                if tool_name in {"click_id", "type_into_id"}:
                    matched_el = snapshot.get(args.get("id"))
                    if tool_name == "click_id":
                        strategy_tool = "click"
                elif tool_name == "click_element":
                    strategy_tool = "click"
                    q = str(args.get("query") or "").strip()
                    if q:
                        found_els = [el for el in snapshot.elements if el.enabled and matches_label(q, el.name)]
                        if len(found_els) == 1:
                            matched_el = found_els[0]
                elif tool_name in {"click", "double_click", "right_click"}:
                    if tool_name == "click" and str(args.get("button", "left") or "left").lower() == "left" and int(args.get("clicks", 1) or 1) == 1:
                        strategy_tool = "click"
                    try:
                        cx, cy = float(args["x"]), float(args["y"])
                        under = [
                            el for el in snapshot.elements
                            if el.enabled and abs(el.x - cx) <= el.width / 2.0 and abs(el.y - cy) <= el.height / 2.0
                        ]
                        if len(under) == 1:
                            matched_el = under[0]
                    except (KeyError, TypeError, ValueError):
                        pass
                if matched_el is not None:
                    identity = (matched_el.control_type, matched_el.name, matched_el.automation_id, matched_el.dialog)
                    target_sig = f"control={hash(identity):x}"
                    evidence = (snapshot.hwnd, snapshot.current_url, snapshot.dialog_visible,
                                matched_el.x // 10, matched_el.y // 10)
                if state.is_strategy_blocked(strategy_tool, target_sig, evidence):
                    msg = (
                        f"Blocked repeated failing strategy {tool_name}({target_sig}) on unchanged screen evidence. "
                        "Choose a different method or stop."
                    )
                    action_history.append(f"Step {step}: {tool_name} FAILED ({msg})")
                    self._emit_step(msg)
                    state.transition("unknown")
                    return VisionOutcome(
                        reply="Task completion unconfirmed. Stopped after repeated identical failures on unchanged screen state.",
                        steps_taken=step,
                        history_summary="\n".join(action_history[-6:]),
                        status="unknown",
                    )

                if tool_name == "ask_user":
                    question = str(args.get("question", "")).strip() or "Could you confirm how you want me to proceed?"
                    action_history.append(f"Step {step}: asked user -> {question}")
                    state.transition("needs_user")
                    return VisionOutcome(
                        reply=question,
                        needs_followup=True, status="needs_user",
                        steps_taken=step,
                        history_summary="\n".join(action_history[-6:]),
                    )

                if tool_name == "zoom_region":
                    try:
                        zx = SafetyGuard.validate_norm_coord(args.get("x"), "x")
                        zy = SafetyGuard.validate_norm_coord(args.get("y"), "y")
                        zw = float(args.get("width", 240.0) or 240.0)
                        zh = float(args.get("height", 240.0) or 240.0)
                        z_bytes, bounds = self.screen.capture_zoom(zx, zy, width=zw, height=zh)
                        pending_zoom = (z_bytes, bounds)
                        summary = f"Zoomed into x=[{bounds[0]}..{bounds[2]}], y=[{bounds[1]}..{bounds[3]}]"
                        action_history.append(f"Step {step}: {summary}")
                        self._emit_step(summary)
                        break
                    except Exception as exc:
                        action_history.append(f"Step {step}: zoom_region FAILED ({exc})")
                        self._emit_step(f"zoom_region failed: {exc}")
                        break

                if tool_name in {"type_into_id", "type_text"} and bool(args.get("press_enter")) and last_delivered_submit is not None:
                    cur_el = snapshot.get(args.get("id")) if tool_name == "type_into_id" else None
                    cur_target = cur_el.name if cur_el else ""
                    prev_hwnd, prev_tool, prev_target = last_delivered_submit
                    if prev_hwnd == snapshot.hwnd and (
                        tool_name == "type_text" or (cur_target and cur_target == prev_target)
                    ):
                        msg = (
                            f"Duplicate send blocked: text + Enter was already delivered to "
                            f"{cur_target or 'this field'}. Wait or read the screen response instead of re-sending."
                        )
                        action_history.append(f"Step {step}: {tool_name} SKIPPED ({msg})")
                        self._emit_step(msg)
                        trace("OS", "duplicate_input_blocked", msg, level="warn",
                              meta={"tool": tool_name, "target": cur_target, "task_id": state.task_id})
                        break

                if tool_name in _MUTATING_VERIFY_TOOLS:
                    ambig = ambiguous_input_question(
                        ephemeral_correction or user_goal,
                        snap=snapshot,
                        spoken_context=prior_context,
                        has_pending_confirmation=bool(state.confirmed_risky),
                    )
                    if ambig:
                        action_history.append(f"Step {step}: asked user -> {ambig}")
                        state.transition("needs_user")
                        return VisionOutcome(
                            reply=ambig,
                            needs_followup=True,
                            status="needs_user",
                            steps_taken=step,
                            history_summary="\n".join(action_history[-6:]),
                        )
                    risk_gate = risky_action_confirmation_needed(
                        tool_name,
                        args,
                        snap=snapshot,
                        user_text=ephemeral_correction or user_goal,
                        confirmed=state.confirmed_risky,
                        confirm_sensitive=self.safety.confirm_sensitive,
                    )
                    if risk_gate:
                        state.pending_confirmation = risk_gate["key"]
                        question = risk_gate["question"]
                        action_history.append(f"Step {step}: confirmation required -> {question}")
                        state.transition("needs_user")
                        return VisionOutcome(
                            reply=question,
                            needs_followup=True,
                            status="needs_user",
                            steps_taken=step,
                            history_summary="\n".join(action_history[-6:]),
                        )

                with trace_attempt() as attempt_id:
                    result = check_click(requested, tool_name, args, snapshot)
                    if result is None:
                        result = self.os_executor.execute(tool_name, args)
                    if tool_name in _MUTATING_VERIFY_TOOLS:
                        outcome = ActionOutcome.record(tool_name, result, mode="vision", attempt_id=attempt_id)
                        attempts.append((outcome, result))
                browser_info = None
                if tool_name == "browser_control":
                    op_name = str(args.get("operation") or "")
                    if op_name == "activate" and result.get("ok") and result.get("pending"):
                        state.record_outstanding("browser_control", "activate", needs_reconciliation=True)
                    elif op_name == "inspect" and result.get("ok") and not result.get("pending"):
                        state.resolve_outstanding("browser_control")
                    if result.get("controls") is not None:
                        browser_info = (snapshot.browser_stamp, {k: result[k] for k in
                                        ("controls", "gaps", "truncated", "state", "pending", "confirmed")})
                if result.get("ok"):
                    if tool_name in _MUTATING_VERIFY_TOOLS and state._failure_counts:
                        action_succeeded_since_failure = True
                    if (
                        tool_name in {"find_ui_elements", "list_windows", "set_slider"}
                        or (tool_name in {"windows_settings", "setting_control"} and str(args.get("operation") or "").strip().lower() == "read")
                        or (tool_name == "browser_control" and str(args.get("operation") or "").strip().lower() == "inspect")
                    ):
                        fresh_read_done = True
                    state.transition("verify")
                    summary = result.get("detail") or f"{tool_name} succeeded"
                    if tool_name == "list_windows":
                        summary = f"Listed {len(result.get('windows', []))} windows"
                    state.record_completed_step(tool_name, summary)
                    history_entry = f"Step {step}: {summary}"
                    if tool_name == "find_ui_elements":
                        if result.get("scan_truncated"):
                            history_entry += " (partial scan, inspect the current frame before choosing a target)"
                        preview = format_elements_preview(result.get("elements"))
                        if preview:
                            history_entry += f" -> {preview}"
                    focused = result.get("focused_element")
                    if isinstance(focused, dict) and (focused.get("name") or focused.get("control_type")):
                        f_name = str(focused.get("name") or "").strip()
                        f_type = str(focused.get("control_type") or "").strip()
                        history_entry += f" (focused: {f_name or '(unnamed)'} [{f_type}])"
                    action_history.append(history_entry)
                    if tool_name in _MUTATING_VERIFY_TOOLS:
                        action_history[-1] += f" | delivery={outcome.delivery}, effect={outcome.effect}"
                        if result.get("next_step"):
                            action_history[-1] += " | " + result["next_step"]
                    self._emit_step(f"{summary}")

                    if tool_name in _MUTATING_VERIFY_TOOLS:
                        px_norm = result.get("x", args.get("x"))
                        py_norm = result.get("y", args.get("y"))
                        t_name = str(result.get("element_name") or "")
                        prev_action = {
                            "tool": tool_name,
                            "window": active_win,
                            "x": px_norm,
                            "y": py_norm,
                            "press_enter": bool(args.get("press_enter")),
                            "target_name": t_name,
                        }
                        if result.get("control_type") == "Hyperlink":
                            prev_action["link_snapshot"] = snapshot
                        if tool_name in {"type_into_id", "type_text"} and bool(args.get("press_enter")):
                            last_delivered_submit = (snapshot.hwnd, tool_name, t_name)
                        else:
                            last_delivered_submit = None
                else:
                    err = result.get("error", "action failed")
                    state.record_failure(
                        tool=strategy_tool,
                        target=target_sig,
                        error=str(err),
                        obs_sig=evidence,
                        dialog_visible=snapshot.dialog_visible,
                    )
                    history_entry = f"Step {step}: {tool_name} FAILED ({err})"
                    if result.get("recovery"):
                        history_entry += f" | {result['recovery']}"
                    avail = format_elements_preview(result.get("available_elements"), limit=6)
                    if avail:
                        history_entry += f" | available: {avail}"
                    action_history.append(history_entry)
                    self._emit_step(f"{tool_name} failed: {err}")
                    # Later calls may depend on this action, including typing after a click.
                    # Re-observe instead of executing the remainder of a stale batch.
                    break

                if tool_name == "browser_control":
                    break
                delay = self._settle_delay(tool_name)
                if delay <= 0 and tool_name == "windows_settings" and str(args.get("operation") or "").strip().lower() == "open_page":
                    delay = self._settle_delay("open_url")
                if delay > 0:
                    self.safety.sleep_interruptible(delay)
                if result.get("control_type") in {"CheckBox", "Hyperlink"}:
                    break

        state.transition("unknown")
        return VisionOutcome(
            reply="Stopped after reaching the step limit so I don't loop forever. Tell me if you want me to continue.",
            steps_taken=limit,
            history_summary="\n".join(action_history[-6:]),
            status="unknown",
        )
