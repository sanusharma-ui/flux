"""Unified validated OS tool executor and Gemini-ready tool declarations."""

from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.os_control.grounding import GroundedElement, GroundingSnapshot
from backend.os_control.ocr_grounder import WindowsOcrGrounder
from backend.os_control.safety import AbortRequested, SafetyGuard, SafetyViolation
from backend.os_control.screen import ScreenCapture
from backend.os_control.ui_automation import UIAutomationInspector, score_element_match
from backend.os_control.windows_input import WindowsController
from backend.telemetry import trace


# Structured tool schema ready for Gemini Function Calling / Gemini Live API in Phase 3 & 4.
TOOL_DECLARATIONS: List[Dict[str, Any]] = [
    {
        "name": "click",
        "description": "Click at normalized screen coordinates (x, y) where 0..1000 spans top-left to bottom-right of the primary display.",
        "parameters": {
            "type": "object",
            "properties": {
                "x": {"type": "number", "description": "Horizontal coordinate (0 to 1000)."},
                "y": {"type": "number", "description": "Vertical coordinate (0 to 1000)."},
                "button": {"type": "string", "enum": ["left", "right", "middle"]},
                "clicks": {"type": "integer", "description": "Number of clicks (1 or 2)."},
            },
            "required": ["x", "y"],
        },
    },
    {
        "name": "double_click",
        "description": "Double-click at normalized screen coordinates (x, y) in [0..1000].",
        "parameters": {
            "type": "object",
            "properties": {
                "x": {"type": "number"},
                "y": {"type": "number"},
            },
            "required": ["x", "y"],
        },
    },
    {
        "name": "right_click",
        "description": "Right-click at normalized screen coordinates (x, y) in [0..1000].",
        "parameters": {
            "type": "object",
            "properties": {
                "x": {"type": "number"},
                "y": {"type": "number"},
            },
            "required": ["x", "y"],
        },
    },
    {
        "name": "move",
        "description": "Move the mouse cursor to normalized coordinates (x, y) in [0..1000] without clicking.",
        "parameters": {
            "type": "object",
            "properties": {
                "x": {"type": "number"},
                "y": {"type": "number"},
            },
            "required": ["x", "y"],
        },
    },
    {
        "name": "drag",
        "description": "Drag with the left mouse button from (x1, y1) to (x2, y2) in normalized [0..1000] coordinates.",
        "parameters": {
            "type": "object",
            "properties": {
                "x1": {"type": "number"},
                "y1": {"type": "number"},
                "x2": {"type": "number"},
                "y2": {"type": "number"},
            },
            "required": ["x1", "y1", "x2", "y2"],
        },
    },
    {
        "name": "scroll",
        "description": "Hover inside the intended scrollable content pane and send wheel input. Positive amount scrolls up, negative scrolls down (use -5 to -8 for a noticeable scroll down on YouTube/web pages). Choose x,y in the main content area (away from FLUX HUD, overlays, and toolbars). Verify content movement afterward.",
        "parameters": {
            "type": "object",
            "properties": {
                "amount": {"type": "integer", "description": "Wheel notches (-25 to 25). Positive = up, negative = down (e.g. -6 to scroll down)."},
                "target_window": {"type": "string", "description": "Title (or distinctive app/site name like 'YouTube', 'Instagram', 'Chrome') of the intended foreground window. Focus it first; never select FLUX chat."},
                "x": {"type": "number", "description": "Normalized X inside target scrollable pane (e.g. 500)."},
                "y": {"type": "number", "description": "Normalized Y inside target scrollable pane (e.g. 500)."},
            },
            "required": ["amount", "x", "y", "target_window"],
        },
    },
    {
        "name": "type_text",
        "description": "Type Unicode text (supports English, Hindi, Hinglish, emoji) into the currently focused field.",
        "parameters": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Exact text to type."},
                "press_enter": {"type": "boolean", "description": "Whether to press Enter after typing."},
            },
            "required": ["text"],
        },
    },
    {
        "name": "press_key",
        "description": "Press a single keyboard key (e.g. enter, tab, escape, backspace, space, up, down, win, f5).",
        "parameters": {
            "type": "object",
            "properties": {
                "key": {"type": "string"},
            },
            "required": ["key"],
        },
    },
    {
        "name": "hotkey",
        "description": "Press a keyboard shortcut combination (e.g. ['ctrl', 'c'], ['alt', 'tab'], ['ctrl', 'l']).",
        "parameters": {
            "type": "object",
            "properties": {
                "keys": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["keys"],
        },
    },
    {
        "name": "open_app",
        "description": "Launch a Windows application by name (e.g. Chrome, WhatsApp, Notepad, Calculator, VS Code, Explorer).",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
            },
            "required": ["name"],
        },
    },
    {
        "name": "open_url",
        "description": "Open an http/https URL in the user's real default browser.",
        "parameters": {
            "type": "object",
            "properties": {
                "url": {"type": "string"},
            },
            "required": ["url"],
        },
    },
    {
        "name": "focus_window",
        "description": "Bring an open Windows application window to the foreground by partial title match.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "list_windows",
        "description": "Return a list of currently open visible desktop window titles.",
        "parameters": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "wait",
        "description": "Wait briefly for an app or page to finish loading (0.1 to 15 seconds).",
        "parameters": {
            "type": "object",
            "properties": {
                "seconds": {"type": "number"},
            },
            "required": ["seconds"],
        },
    },
    {
        "name": "highlight_screen",
        "description": (
            "Skydive Guidance Mode: draw a glowing highlight box and callout label on the user's screen "
            "WITHOUT clicking, to visually show where a button, menu, or setting is located."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "x": {"type": "number", "description": "Center X coordinate (0 to 1000)."},
                "y": {"type": "number", "description": "Center Y coordinate (0 to 1000)."},
                "label": {"type": "string", "description": "Short guidance label (e.g. 'Click Dark Mode here')."},
                "width": {"type": "number", "description": "Optional box width in 0..1000 units (default 110)."},
                "height": {"type": "number", "description": "Optional box height in 0..1000 units (default 55)."},
                "duration": {"type": "number", "description": "Seconds to keep highlight visible (2 to 15, default 6)."},
            },
            "required": ["x", "y", "label"],
        },
    },
    {
        "name": "clear_highlights",
        "description": "Clear all visual guidance highlight boxes from the screen overlay.",
        "parameters": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "find_ui_elements",
        "description": (
            "Inspect the active foreground Windows app via Windows UI Automation and return visible interactive "
            "elements (buttons, search bars, tabs, links, inputs, menu items) with exact normalized (x, y) "
            "coordinates in [0..1000]."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Optional text or label filter (e.g. 'Search', 'Play', 'Send')."},
                "control_type": {"type": "string", "description": "Optional control type filter (e.g. 'Button', 'Edit', 'Hyperlink', 'TabItem', 'MenuItem')."},
                "limit": {"type": "integer", "description": "Maximum number of elements to return (1 to 50, default 25)."},
            },
        },
    },
    {
        "name": "click_element",
        "description": (
            "Find the best matching visible interactive UI element in the active foreground window by name or label "
            "(e.g. 'Search', 'Play', 'Send', 'Address and search bar') via Windows UI Automation and click its exact center. "
            "Prefer this over raw click(x, y) for named buttons, search bars, links, tabs, and inputs."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Visible name or label of the UI element to click."},
                "control_type": {"type": "string", "description": "Optional control type hint (e.g. 'Button', 'Edit', 'Hyperlink', 'TabItem', 'MenuItem')."},
                "clicks": {"type": "integer", "description": "Number of left clicks (1 or 2, default 1)."},
            },
            "required": ["query"],
        },
    },
]


# Extra tools available to the screenshot-based vision engine, which shows the model a numbered
# Set-of-Mark element map every step. (Gemini Live keeps the base TOOL_DECLARATIONS.)
GROUNDED_TOOL_DECLARATIONS: List[Dict[str, Any]] = TOOL_DECLARATIONS + [
    {
        "name": "click_id",
        "description": (
            "MOST ACCURATE way to click. Click the UI element tagged with number [id] on the latest screenshot / "
            "UI element table. FLUX re-checks that this element is still under the pointer before clicking."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "id": {"type": "integer", "description": "Element number from the latest UI element table."},
                "button": {"type": "string", "enum": ["left", "right"]},
                "clicks": {"type": "integer", "description": "1 (default) or 2 for double-click."},
            },
            "required": ["id"],
        },
    },
    {
        "name": "type_into_id",
        "description": (
            "Click the input/search/message field tagged [id], optionally clear it, then type text. "
            "Refuses password fields."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "id": {"type": "integer", "description": "Element number of the text field."},
                "text": {"type": "string", "description": "Exact text to type."},
                "press_enter": {"type": "boolean", "description": "Press Enter after typing."},
                "clear_first": {"type": "boolean", "description": "Select-all and delete existing text first."},
            },
            "required": ["id", "text"],
        },
    },
]

_GROUNDING_MAX_AGE_S = 60.0
_TEXT_INPUT_TYPES = frozenset({"Edit", "ComboBox", "Document"})
_FOCUSED_ELEMENT_TOOLS = frozenset({"click", "double_click", "type_text", "press_key"})
_NON_MUTATING_TOOLS = frozenset({"list_windows", "find_ui_elements", "wait", "highlight_screen", "clear_highlights"})


class OSExecutor:
    """Dispatches validated OS tool calls with safety checks and optional visual overlay hooks."""

    def __init__(
        self,
        controller: Optional[WindowsController] = None,
        safety: Optional[SafetyGuard] = None,
        on_action_point: Optional[Callable[[float, float, str], None]] = None,
        on_highlight: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_clear_highlights: Optional[Callable[[], None]] = None,
        ui_inspector: Optional[UIAutomationInspector] = None,
        ocr_grounder: Optional[WindowsOcrGrounder] = None,
        screen: Optional[ScreenCapture] = None,
    ):
        self.safety = safety or (controller.safety if controller else SafetyGuard())
        self.controller = controller or WindowsController(safety=self.safety)
        self.on_action_point = on_action_point
        self.on_highlight = on_highlight
        self.on_clear_highlights = on_clear_highlights
        self.ui_inspector = ui_inspector or UIAutomationInspector()
        self._ocr_grounder = ocr_grounder
        self._screen = screen
        self.grounding: Optional[GroundingSnapshot] = None
        # Set after any pointer action: later click_id calls in the same batch must be re-verified
        # strictly because the screen may have changed since the element map was built.
        self._grounding_dirty = False

    def _resolve_via_ocr(self, query: str) -> Optional[Dict[str, Any]]:
        """Fallback: locate an unambiguous visible text label on screen via Windows WinRT OCR."""
        # Skip OCR in mocked/unit-test environments unless an explicit ocr_grounder was injected.
        if self._ocr_grounder is None and getattr(self.ui_inspector, "_element_provider", None) is not None:
            return None
        grounder = self._ocr_grounder or WindowsOcrGrounder(timeout_s=2.0)
        screen = self._screen or ScreenCapture()
        try:
            img = screen._grab_pil()
            ocr_elements = grounder.scan_image(img)
        except Exception:
            return None
        if not ocr_elements:
            return None

        ranked = []
        for el in ocr_elements:
            sc = score_element_match(el, query, control_type="")
            if sc >= 55.0:
                ranked.append((sc, el))
        ranked.sort(key=lambda item: item[0], reverse=True)
        if not ranked:
            return None
        best_score, best = ranked[0]
        for sc, cand in ranked[1:]:
            if best_score - sc >= 8.0:
                break
            if abs(int(cand["x"]) - int(best["x"])) > 15 or abs(int(cand["y"]) - int(best["y"])) > 15:
                return None  # Ambiguous OCR matches
        return {
            "name": str(best["name"]),
            "control_type": "Text (OCR)",
            "x": int(best["x"]),
            "y": int(best["y"]),
        }

    def set_grounding(self, snapshot: Optional[GroundingSnapshot]) -> None:
        """Bind the numbered element map that the model saw on the latest screenshot."""
        self.grounding = snapshot
        self._grounding_dirty = False

    @staticmethod
    def _label_matches(target: GroundedElement, node: Dict[str, Any]) -> bool:
        want = target.name.strip().casefold()
        if not want:
            return False
        for key in ("name", "help", "automation_id"):
            if str(node.get(key, "") or "").strip().casefold() == want:
                return True
        # Unnamed inputs are labelled with their control type ("Edit") by the scanner.
        return want == target.control_type.casefold() and str(node.get("control_type", "")) == target.control_type

    def _resolve_grounded(self, raw_id: Any) -> Tuple[GroundedElement, float, float, str]:
        """Map an element number to fresh, verified click coordinates or raise SafetyViolation."""
        snap = self.grounding
        if snap is None or not len(snap):
            raise SafetyViolation("No numbered element map for the current screen. Use click_element or click(x, y).")
        if isinstance(raw_id, bool):
            raise SafetyViolation("id must be an element number.")
        el = snap.get(raw_id)
        if el is None:
            raise SafetyViolation(f"Element [{raw_id}] is not in the latest UI element table (valid 1..{len(snap)}).")
        if snap.age_s() > _GROUNDING_MAX_AGE_S:
            raise SafetyViolation("Element map is stale; re-observe the screen before clicking by id.")
        active = self.controller.get_active_window()
        if snap.hwnd and int(active.get("hwnd") or 0) != snap.hwnd:
            raise SafetyViolation(
                "Foreground window changed since the element map was built; re-observe before clicking by id."
            )

        nx, ny = float(el.x), float(el.y)
        # 1) Exact hit-test: is the intended element really the topmost thing at that pixel?
        chain = self.ui_inspector.elements_at_point(nx, ny) if hasattr(self.ui_inspector, "elements_at_point") else []
        if chain:
            if any(self._label_matches(el, node) for node in chain):
                return el, nx, ny, "verified by hit-test"
            found = next((str(n.get("name") or n.get("control_type") or "") for n in chain if n.get("name")), "")
            raise SafetyViolation(
                f"Element [{el.id}] {el.name!r} is no longer under its expected position"
                + (f" (found {found!r} there)" if found else "")
                + ". A popup may cover it or the page changed; re-observe."
            )

        # 2) Hit-test unavailable: fall back to a fresh scan, allowing small layout shifts.
        fresh: List[Dict[str, Any]] = []
        scan = getattr(self.ui_inspector, "scan_elements", None)
        if callable(scan):
            try:
                fresh = scan(timeout_s=0.6) or []
            except Exception:
                fresh = []
        if fresh:
            same = [
                e for e in fresh
                if str(e.get("name", "")).strip().casefold() == el.name.strip().casefold()
                and str(e.get("control_type", "")) == el.control_type
            ]
            if same:
                best = min(same, key=lambda e: (float(e["x"]) - nx) ** 2 + (float(e["y"]) - ny) ** 2)
                dist = ((float(best["x"]) - nx) ** 2 + (float(best["y"]) - ny) ** 2) ** 0.5
                if dist <= 40.0:
                    return el, float(best["x"]), float(best["y"]), "verified by rescan"
            raise SafetyViolation(f"Element [{el.id}] {el.name!r} is no longer visible where expected; re-observe.")
        if self._grounding_dirty:
            raise SafetyViolation("Screen may have changed after the previous action; re-observe before clicking by id.")
        return el, nx, ny, "unverified (UI Automation unavailable)"

    def _safe_focused_element(self, timeout_s: float = 0.12) -> Optional[Dict[str, Any]]:
        try:
            fe = self.ui_inspector.get_focused_element(timeout_s=timeout_s)
            return fe if isinstance(fe, dict) else None
        except Exception:
            return None

    def _notify_point(self, nx: float, ny: float, tool: str) -> None:
        if self.on_action_point:
            try:
                self.on_action_point(float(nx), float(ny), tool)
            except Exception:
                pass

    def execute(self, tool_name: str, args: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Validate and execute one OS tool call. Raises AbortRequested if halted."""
        params = args if isinstance(args, dict) else {}
        name = str(tool_name).strip().lower()

        try:
            self.safety.check()
            if name not in _NON_MUTATING_TOOLS and name not in {"click_id", "type_into_id"}:
                self._grounding_dirty = True
            if name == "click":
                nx, ny = params["x"], params["y"]
                button = str(params.get("button", "left"))
                clicks = int(params.get("clicks", 1))
                self._notify_point(nx, ny, name)
                px, py = self.controller.click(nx, ny, button=button, clicks=clicks)
                detail = f"Clicked ({px}, {py}) [{button} x{clicks}]"

            elif name == "double_click":
                nx, ny = params["x"], params["y"]
                self._notify_point(nx, ny, name)
                px, py = self.controller.double_click(nx, ny)
                detail = f"Double-clicked ({px}, {py})"

            elif name == "right_click":
                nx, ny = params["x"], params["y"]
                self._notify_point(nx, ny, name)
                px, py = self.controller.right_click(nx, ny)
                detail = f"Right-clicked ({px}, {py})"

            elif name == "move":
                nx, ny = params["x"], params["y"]
                self._notify_point(nx, ny, name)
                px, py = self.controller.move(nx, ny)
                detail = f"Moved cursor to ({px}, {py})"

            elif name == "drag":
                self._notify_point(params["x1"], params["y1"], name)
                start, end = self.controller.drag(params["x1"], params["y1"], params["x2"], params["y2"])
                detail = f"Dragged from {start} to {end}"

            elif name == "scroll":
                target_window = str(params.get("target_window", "")).strip()
                active_title = str(self.controller.get_active_window().get("title", "")).strip()
                if not target_window or not active_title:
                    raise SafetyViolation(
                        f"Scroll target_window must match the intended foreground window title (current foreground: {active_title!r}). "
                        "Use list_windows and focus_window, then inspect the content pane."
                    )
                tw_l = target_window.casefold()
                act_l = active_title.casefold()
                # Allow exact match, substring match (e.g. "YouTube" in "(3) Song - YouTube - Google Chrome"),
                # or all meaningful words matching so notification counts / Unicode dashes don't break scrolling.
                tw_words = [w for w in tw_l.replace("-", " ").replace("|", " ").split() if len(w) >= 2]
                matches_active = (
                    tw_l == act_l
                    or (len(tw_l) >= 3 and tw_l in act_l)
                    or (bool(tw_words) and all(w in act_l for w in tw_words))
                )
                if not matches_active:
                    raise SafetyViolation(
                        f"Scroll target_window {target_window!r} does not match the foreground window {active_title!r}. "
                        f"Call focus_window({target_window!r}) first or pass target_window={active_title!r}."
                    )
                amount = int(params["amount"])
                nx = params.get("x")
                ny = params.get("y")
                if nx is None or ny is None or amount == 0:
                    raise SafetyViolation("Choose x,y inside the scrollable pane and a nonzero amount; no scroll input sent.")
                trace("OS", "scroll_attempt", "Sending wheel input to target pane", meta={"x": nx, "y": ny, "amount": amount, "active_window": active_title})
                if nx is not None and ny is not None:
                    self._notify_point(nx, ny, name)
                moved = self.controller.scroll(amount, nx=nx, ny=ny)
                detail = f"Wheel input sent {'up' if moved > 0 else 'down'} ({abs(moved)} notches); content movement not yet verified"

            elif name == "type_text":
                text = str(params["text"])
                press_enter = bool(params.get("press_enter", False))
                count = self.controller.type_text(text, press_enter=press_enter)
                detail = f"Typed {count} chars" + (" + Enter" if press_enter else "")

            elif name == "press_key":
                key = self.controller.press_key(str(params["key"]))
                detail = f"Pressed {key}"

            elif name == "hotkey":
                keys = params["keys"]
                if not isinstance(keys, list):
                    raise SafetyViolation("hotkey 'keys' must be a list of strings.")
                combo = self.controller.hotkey([str(k) for k in keys])
                detail = f"Pressed {'+'.join(combo)}"
                # After close shortcuts (Alt+F4 / Ctrl+W), check if a Save / Don't save dialog popped up
                # so the model sees the exact dialog button labels immediately instead of retrying Alt+F4.
                combo_set = frozenset(combo)
                if combo_set in {frozenset({"alt", "f4"}), frozenset({"ctrl", "w"})}:
                    self.safety.sleep_interruptible(0.25)
                    try:
                        btns = self.ui_inspector.find_ui_elements(control_type="Button", limit=8, timeout_s=0.35)
                    except Exception:
                        btns = []
                    btn_names = [str(b.get("name", "")).strip() for b in btns if str(b.get("name", "")).strip()]
                    prompt_tokens = ("save", "don't save", "dont save", "discard", "cancel")
                    if any(any(tok in bn.lower() for tok in prompt_tokens) for bn in btn_names):
                        detail += f" (confirmation dialog visible — buttons: {', '.join(btn_names[:6])})"
                        self.safety.log_action(name, detail, ok=True)
                        trace("OS", name, detail, level="ok", meta={"tool": name, "dialog_buttons": btn_names[:6]})
                        return {
                            "ok": True,
                            "action": name,
                            "detail": detail,
                            "dialog_detected": True,
                            "visible_buttons": btn_names[:6],
                            "active_window": self.controller.get_active_window().get("title", ""),
                        }

            elif name == "open_app":
                launched = self.controller.open_app(str(params["name"]))
                detail = f"Opened app: {launched}"

            elif name == "open_url":
                opened = self.controller.open_url(str(params["url"]))
                detail = f"Opened URL: {opened}"

            elif name == "focus_window":
                focused = self.controller.focus_window(str(params["query"]))
                detail = f"Focused window: {focused}"

            elif name == "list_windows":
                windows = self.controller.list_windows()
                titles = [str(w["title"]) for w in windows]
                self.safety.log_action(name, f"{len(titles)} windows", ok=True)
                trace("OS", name, f"Listed {len(titles)} windows", level="ok", meta={"tool": name, "count": len(titles)})
                return {
                    "ok": True,
                    "action": name,
                    "windows": titles,
                    "active_window": self.controller.get_active_window().get("title", ""),
                }

            elif name == "wait":
                waited = self.controller.wait(float(params.get("seconds", 1.0)))
                detail = f"Waited {waited:.2f}s"

            elif name == "highlight_screen":
                nx = SafetyGuard.validate_norm_coord(params["x"], "x")
                ny = SafetyGuard.validate_norm_coord(params["y"], "y")
                label = str(params.get("label", "")).strip() or "Look here"
                raw_w = params.get("width", 110)
                raw_h = params.get("height", 55)
                raw_dur = params.get("duration", 6)
                width = max(30.0, min(500.0, float(110 if raw_w is None else raw_w)))
                height = max(24.0, min(400.0, float(55 if raw_h is None else raw_h)))
                duration = max(2.0, min(15.0, float(6 if raw_dur is None else raw_dur)))
                payload = {
                    "x": round(nx, 2),
                    "y": round(ny, 2),
                    "width": round(width, 2),
                    "height": round(height, 2),
                    "label": label[:120],
                    "duration": round(duration, 2),
                }
                if self.on_highlight:
                    try:
                        self.on_highlight(payload)
                    except Exception:
                        pass
                detail = f"Highlighted ({payload['x']}, {payload['y']}): {payload['label']}"

            elif name == "clear_highlights":
                if self.on_clear_highlights:
                    try:
                        self.on_clear_highlights()
                    except Exception:
                        pass
                detail = "Cleared screen guidance highlights"

            elif name == "find_ui_elements":
                query = str(params.get("query", "") or "").strip()
                control_type = str(params.get("control_type", "") or "").strip()
                raw_limit = params.get("limit", 25)
                limit = max(1, min(50, int(25 if raw_limit is None else raw_limit)))
                elements = self.ui_inspector.find_ui_elements(
                    query=query,
                    control_type=control_type,
                    limit=limit,
                )
                detail = f"Found {len(elements)} UI elements" + (f" matching {query!r}" if query else "")
                self.safety.log_action(name, detail, ok=True)
                trace("OS", name, detail, level="ok", meta={"tool": name, "count": len(elements), "query": query})
                return {
                    "ok": True,
                    "action": name,
                    "detail": detail,
                    "count": len(elements),
                    "elements": elements,
                    "active_window": self.controller.get_active_window().get("title", ""),
                }

            elif name == "click_element":
                query = str(params["query"]).strip()
                if not query:
                    raise SafetyViolation("click_element 'query' cannot be empty.")
                control_type = str(params.get("control_type", "") or "").strip()
                raw_clicks = params.get("clicks", 1)
                clicks = max(1, min(3, int(1 if raw_clicks is None else raw_clicks)))
                before_window = self.controller.get_active_window()
                match = self.ui_inspector.resolve_element(query=query, control_type=control_type)
                matched_via_ocr = False
                if match is None:
                    ocr_match = self._resolve_via_ocr(query)
                    if ocr_match is not None:
                        match = ocr_match
                        matched_via_ocr = True
                if match is None:
                    raw_avail = self.ui_inspector.find_ui_elements(query=query, control_type=control_type, limit=12)
                    if not raw_avail:
                        raw_avail = self.ui_inspector.find_ui_elements(query="", control_type="", limit=12)
                    available = [
                        {
                            "name": e["name"],
                            "control_type": e["control_type"],
                            "x": e["x"],
                            "y": e["y"],
                        }
                        for e in raw_avail[:12]
                    ]
                    detail = f"No unambiguous visible UI element matching {query!r} found in active window; inspect candidates before acting."
                    self.safety.log_action(name, detail, ok=False)
                    trace(
                        "OS",
                        name,
                        detail,
                        level="warn",
                        meta={"tool": name, "query": query, "available_count": len(available)},
                    )
                    return {
                        "ok": False,
                        "action": name,
                        "detail": detail,
                        "error": detail,
                        "available_elements": available,
                        "active_window": self.controller.get_active_window().get("title", ""),
                    }

                after_window = self.controller.get_active_window()
                if before_window.get("hwnd") != after_window.get("hwnd"):
                    raise SafetyViolation("Foreground window changed while resolving the target; inspect the screen again.")
                if not matched_via_ocr:
                    refreshed = self.ui_inspector.resolve_element(query=query, control_type=control_type)
                    final_window = self.controller.get_active_window()
                    if final_window.get("hwnd") != before_window.get("hwnd") or refreshed != match:
                        raise SafetyViolation("UI target changed during resolution; inspect again before clicking.")
                nx, ny = match["x"], match["y"]
                self._notify_point(nx, ny, "click_element")
                px, py = self.controller.click(nx, ny, button="left", clicks=clicks)
                fe = self._safe_focused_element(timeout_s=0.12)
                detail = (
                    f"Clicked element {match['name']!r} ({match['control_type']}) "
                    f"at ({nx}, {ny}) -> px ({px}, {py}) [x{clicks}]"
                )
                self.safety.log_action(name, detail, ok=True)
                trace(
                    "OS",
                    name,
                    detail,
                    level="ok",
                    meta={
                        "tool": name,
                        "element_name": match["name"],
                        "control_type": match["control_type"],
                        "x": nx,
                        "y": ny,
                    },
                )
                return {
                    "ok": True,
                    "action": name,
                    "detail": detail,
                    "x": nx,
                    "y": ny,
                    "element_name": match["name"],
                    "control_type": match["control_type"],
                    "active_window": self.controller.get_active_window().get("title", ""),
                    "focused_element": fe,
                }

            elif name in {"click_id", "type_into_id"}:
                el, nx, ny, how = self._resolve_grounded(params.get("id"))
                if name == "type_into_id":
                    text = str(params["text"])
                    if el.is_password:
                        raise SafetyViolation("Refusing to type into a password field. Ask the user to enter it themselves.")
                    button, clicks = "left", 1
                else:
                    button = str(params.get("button", "left") or "left").strip().lower()
                    if button not in {"left", "right"}:
                        raise SafetyViolation("click_id button must be 'left' or 'right'.")
                    raw_clicks = params.get("clicks", 1)
                    clicks = max(1, min(2, int(1 if raw_clicks is None else raw_clicks)))
                self._grounding_dirty = True
                self._notify_point(nx, ny, name)
                px, py = self.controller.click(nx, ny, button=button, clicks=clicks)
                detail = f"Clicked [{el.id}] {el.name!r} ({el.control_type}) at ({nx:g}, {ny:g}) [{how}]"
                if name == "type_into_id":
                    self.safety.sleep_interruptible(0.12)
                    if bool(params.get("clear_first", False)):
                        self.controller.hotkey(["ctrl", "a"])
                        self.controller.press_key("backspace")
                    count = self.controller.type_text(text, press_enter=bool(params.get("press_enter", False)))
                    detail += f", typed {count} chars" + (" + Enter" if params.get("press_enter") else "")
                fe = self._safe_focused_element(timeout_s=0.12)
                if name == "type_into_id" and el.control_type not in _TEXT_INPUT_TYPES and fe is not None \
                        and str(fe.get("control_type", "")) not in _TEXT_INPUT_TYPES:
                    detail += " (warning: focused control is not a text field; verify the text landed correctly)"
                self.safety.log_action(name, detail, ok=True)
                trace("OS", name, detail, level="ok", meta={
                    "tool": name, "element_id": el.id, "element_name": el.name,
                    "control_type": el.control_type, "x": nx, "y": ny, "verification": how,
                })
                result_ok: Dict[str, Any] = {
                    "ok": True,
                    "action": name,
                    "detail": detail,
                    "x": nx,
                    "y": ny,
                    "element_name": el.name,
                    "control_type": el.control_type,
                    "active_window": self.controller.get_active_window().get("title", ""),
                }
                if fe is not None:
                    result_ok["focused_element"] = fe
                return result_ok

            else:
                raise SafetyViolation(f"Unknown OS tool: {tool_name!r}")

            self.safety.log_action(name, detail, ok=True)
            trace("OS", name, detail, level="ok", meta={"tool": name})
            result: Dict[str, Any] = {
                "ok": True,
                "action": name,
                "detail": detail,
                "active_window": self.controller.get_active_window().get("title", ""),
            }
            if name in _FOCUSED_ELEMENT_TOOLS:
                fe = self._safe_focused_element(timeout_s=0.12)
                if fe is not None:
                    result["focused_element"] = fe
            if name == "scroll":
                result["effect_verified"] = False
                result["verification_required"] = "Confirm content moved in the intended pane before claiming success. If unchanged, inspect target or scroll boundary."
            return result

        except AbortRequested as exc:
            self.safety.log_action(name, "Aborted", ok=False)
            stage = "mouse_takeover" if "mouse takeover" in str(exc).lower() else "safety_abort"
            trace("ERROR", stage, f"OS '{name}' aborted: {exc}", level="error", meta={"tool": name, "reason": str(exc)})
            raise
        except (KeyError, TypeError, ValueError, SafetyViolation, RuntimeError) as exc:
            self.safety.log_action(name, str(exc), ok=False)
            trace("OS", name, f"{name} failed: {exc}", level="error", meta={"tool": name, "error": str(exc)})
            return {
                "ok": False,
                "action": name,
                "error": str(exc),
                "active_window": self.controller.get_active_window().get("title", ""),
            }
