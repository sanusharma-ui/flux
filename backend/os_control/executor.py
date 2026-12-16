"""Unified validated OS tool executor and Gemini-ready tool declarations."""

from typing import Any, Callable, Dict, List, Optional

from backend.os_control.safety import AbortRequested, SafetyGuard, SafetyViolation
from backend.os_control.windows_input import WindowsController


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
        "description": "Scroll the mouse wheel. Positive amount scrolls up, negative scrolls down.",
        "parameters": {
            "type": "object",
            "properties": {
                "amount": {"type": "integer", "description": "Wheel notches (-25 to 25). Positive = up, negative = down."},
                "x": {"type": "number", "description": "Optional normalized X coordinate to hover before scrolling."},
                "y": {"type": "number", "description": "Optional normalized Y coordinate to hover before scrolling."},
            },
            "required": ["amount"],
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
]


class OSExecutor:
    """Dispatches validated OS tool calls with safety checks and optional action-point hooks."""

    def __init__(
        self,
        controller: Optional[WindowsController] = None,
        safety: Optional[SafetyGuard] = None,
        on_action_point: Optional[Callable[[float, float, str], None]] = None,
    ):
        self.safety = safety or (controller.safety if controller else SafetyGuard())
        self.controller = controller or WindowsController(safety=self.safety)
        self.on_action_point = on_action_point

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
        self.safety.check()

        try:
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
                amount = int(params["amount"])
                nx = params.get("x")
                ny = params.get("y")
                if nx is not None and ny is not None:
                    self._notify_point(nx, ny, name)
                moved = self.controller.scroll(amount, nx=nx, ny=ny)
                detail = f"Scrolled {'up' if moved > 0 else 'down'} ({abs(moved)} notches)"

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
                return {
                    "ok": True,
                    "action": name,
                    "windows": titles,
                    "active_window": self.controller.get_active_window().get("title", ""),
                }

            elif name == "wait":
                waited = self.controller.wait(float(params.get("seconds", 1.0)))
                detail = f"Waited {waited:.2f}s"

            else:
                raise SafetyViolation(f"Unknown OS tool: {tool_name!r}")

            self.safety.log_action(name, detail, ok=True)
            return {
                "ok": True,
                "action": name,
                "detail": detail,
                "active_window": self.controller.get_active_window().get("title", ""),
            }

        except AbortRequested:
            self.safety.log_action(name, "Aborted", ok=False)
            raise
        except (KeyError, TypeError, ValueError, SafetyViolation, RuntimeError) as exc:
            self.safety.log_action(name, str(exc), ok=False)
            return {
                "ok": False,
                "action": name,
                "error": str(exc),
                "active_window": self.controller.get_active_window().get("title", ""),
            }
