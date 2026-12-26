"""Unified validated OS tool executor and Gemini-ready tool declarations."""

from copy import copy
import math
import os
from backend.browser_engine.browser_actions import BrowserActions, BROWSER_TOOL
from backend.os_control.settings import SettingsController, SETTING_TOOL
from backend.windows_settings_engine import WindowsSettingsEngine
import time
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.os_control.grounding import GroundedElement, GroundingSnapshot
from backend.os_control.click_points import visual_points
from backend.os_control.intent import matches_label
from backend.os_control.ocr_grounder import WindowsOcrGrounder
from backend.os_control.observation import context_key
from backend.os_control.safety import AbortRequested, SafetyGuard, SafetyViolation
from backend.os_control.screen import ScreenCapture, vertical_motion, _to_gray_small, region_diff
from backend.os_control.ui_automation import TARGET_SCAN_SECONDS, UIAutomationInspector, score_element_match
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
        "name": "maximize_window",
        "description": "Maximize the foreground main window if content is cramped. Inspect the fresh layout before clicking.",
        "parameters": {"type": "object", "properties": {"title": {"type": "string",
                       "description": "Exact foreground title from list_windows."}}, "required": ["title"]},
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
        "name": "take_screenshot",
        "description": (
            "Capture the primary display immediately and save it as a PNG in the user's Pictures\\Screenshots folder. "
            "ALWAYS use this tool instead of pressing Win+PrintScreen or PrintScreen when the user asks to take a screenshot."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "filename": {
                    "type": "string",
                    "description": "Optional filename (e.g. 'my-shot.png'). Omit to auto-name with a timestamp.",
                },
            },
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
    {
        "name": "set_slider",
        "description": (
            "Set a UI Slider control (e.g. Brightness, Volume) to an exact numeric value via UI Automation "
            "RangeValuePattern and verify the read-back value. Always use this instead of clicking a slider."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "element": {
                    "type": "string",
                    "description": "Slider label (e.g. 'Brightness') or numbered badge id from the UI element table.",
                },
                "value": {
                    "type": "number",
                    "description": "Target numeric value within the slider's range (e.g. 40 for 40%).",
                },
            },
            "required": ["element", "value"],
        },
    },
]


WINDOWS_SETTINGS_TOOL: Dict[str, Any] = {
    "name": "windows_settings",
    "description": (
        "Search (English, Hindi, Hinglish), explain, list categories, open official ms-settings: pages "
        "(or get manual File Explorer paths), and read allowlisted Windows 10/11 preferences. "
        "HOW TO CHANGE A SETTING: "
        "(1) Call search to find the exact setting id and risk_tier. "
        "(2) For apps_theme ('dark'/'light'), you may use setting_control directly. For all other non-restricted "
        "settings (reversible_preference or sensitive_confirm), call open_page (or navigate Explorer sub_path), "
        "then change toggles/dropdowns via click_id / click_element and sliders via set_slider(element, value), "
        "and verify on screen. ownership_unavailable or no_direct_api only means direct "
        "registry writes are off — always proceed via open_page + UI controls, never tell the user to click it manually. "
        "(3) SENSITIVE ASK-USER RULE: For sensitive_confirm settings (Wi-Fi/Bluetooth/Airplane/Proxy/VPN/Privacy/"
        "Startup/Clipboard/File Explorer flags/Windows Update/GPU), ask the user briefly (ask_user or verbally in Live Mode) "
        "before toggling unless already explicitly confirmed, then apply it via UI controls. "
        "(4) Only hand off to the user after opening the page for restricted_handoff (Security/Defender/BitLocker/UAC/"
        "Accounts/PIN/Recovery), or when blocked by passwords, OTPs, admin consent, or Group Policy."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "operation": {
                "type": "string",
                "enum": ["categories", "search", "explain", "open_page", "read", "apply", "restore"],
            },
            "setting": {
                "type": "string",
                "description": "Exact lowercase setting ID from search results (e.g. 'apps_theme', 'wifi', 'windows_security').",
            },
            "query": {"type": "string", "description": "Search keywords when operation='search'."},
            "category": {"type": "string", "description": "Optional category filter when operation='search'."},
            "limit": {"type": "integer", "description": "Optional max search results (1-25, default 6) when operation='search'."},
            "value": {"type": "string", "description": "Desired typed value for direct preferences (e.g. 'dark', 'light', 'on', 'off')."},
        },
        "required": ["operation"],
    },
}

# Extra tools available to grounded agents (Vision + Gemini Live).
if os.getenv("FLUX_CDP_SESSION") and os.getenv("FLUX_CDP_ORIGIN"):
    TOOL_DECLARATIONS.append(BROWSER_TOOL)
if os.getenv("FLUX_SETTINGS_ADAPTER") != "0":
    TOOL_DECLARATIONS.append(SETTING_TOOL)
    TOOL_DECLARATIONS.append(WINDOWS_SETTINGS_TOOL)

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
    {
        "name": "scroll_until_visible",
        "description": (
            "Scroll a pane step by step until a UI element / text label matching `query` becomes visible "
            "(e.g. a song title in a results list, a 'Save' button at the bottom of a settings page). "
            "Stops automatically when the target appears or the end of the content is reached. "
            "Set click=true to also click it when exactly one match is visible."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Visible label/text to look for."},
                "target_window": {"type": "string", "description": "Title (or distinctive part) of the foreground window."},
                "x": {"type": "number", "description": "Normalized X inside the scrollable content pane."},
                "y": {"type": "number", "description": "Normalized Y inside the scrollable content pane."},
                "direction": {"type": "string", "enum": ["down", "up"]},
                "max_scrolls": {"type": "integer", "description": "Maximum scroll steps (1 to 15, default 8)."},
                "click": {"type": "boolean", "description": "Click the element once found (default false)."},
                "control_type": {"type": "string", "description": "Optional control type hint (e.g. 'Hyperlink', 'Button')."},
            },
            "required": ["query", "target_window", "x", "y"],
        },
    },
]

_GROUNDING_MAX_AGE_S = 60.0
# Scroll effect verification: wait for smooth-scroll animation, then compare a large box around the pointer.
_SCROLL_SETTLE_S = 0.28
_SCROLL_VERIFY_RADIUS = 220.0
_SCROLL_MOVED_DIFF = 1.0
_SCROLL_SEARCH_NOTCHES = 5
_TEXT_INPUT_TYPES = frozenset({"Edit", "ComboBox", "Document"})
_FOCUSED_ELEMENT_TOOLS = frozenset({"click", "double_click", "type_text", "press_key"})
_NON_MUTATING_TOOLS = frozenset({
    "list_windows",
    "find_ui_elements",
    "wait",
    "highlight_screen",
    "clear_highlights",
    "take_screenshot",
})


class _RetryBlocked(SafetyViolation):
    """A prior press may have succeeded. Require different evidence."""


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
        self.browser = BrowserActions(error_cls=SafetyViolation)
        self.settings = SettingsController(sleep_fn=self.safety.sleep_interruptible)
        self.windows_settings = WindowsSettingsEngine(sleep_fn=self.safety.sleep_interruptible)
        self.controller = controller or WindowsController(safety=self.safety)
        self.on_action_point = on_action_point
        self.on_highlight = on_highlight
        self.on_clear_highlights = on_clear_highlights
        self.ui_inspector = ui_inspector or UIAutomationInspector()
        self._ocr_grounder = ocr_grounder
        self._screen = screen
        self.grounding: Optional[GroundingSnapshot] = None
        self._observation_invalid = False
        self._input_binding = None
        self.reset_click_history()
        # Set after any pointer action: later click_id calls in the same batch must be re-verified
        # strictly because the screen may have changed since the element map was built.
        self._grounding_dirty = False

    def for_screen(self, screen: ScreenCapture) -> "OSExecutor":
        """Share the controller and safety guard, isolate each session's observation."""
        executor = copy(self)
        executor._screen = screen
        executor.reset_click_history()
        executor.reset_input_binding()
        executor.set_grounding(None)
        return executor

    def _resolve_via_ocr(self, query: str) -> Optional[Dict[str, Any]]:
        """Fallback: locate an unambiguous visible text label on screen via Windows WinRT OCR."""
        # Skip OCR in mocked/unit-test environments unless an explicit ocr_grounder was injected.
        if self._ocr_grounder is None and getattr(self.ui_inspector, "_element_provider", None) is not None:
            return None
        grounder = self._ocr_grounder or WindowsOcrGrounder(timeout_s=2.0)
        screen = self._screen or ScreenCapture()
        # OCR has no parent hierarchy. Never use it to escape a modal scope.
        if (getattr(self.ui_inspector, "dialog_visible", False) is True
                or (self.grounding is not None and self.grounding.dialog_visible)):
            trace("OS", "target_probe", "OCR skipped inside dialog", meta={"reason": "dialog_scope"})
            return None
        started = time.monotonic()
        bounds = self.controller.get_active_window().get("bounds")
        try:
            img = screen._grab_pil()
            if bounds and isinstance(grounder, WindowsOcrGrounder):
                ocr_elements = grounder.scan_region(img, bounds, query=query)
            else:
                ocr_elements = grounder.scan_image(img)
        except Exception:
            return None
        exact = [el for el in ocr_elements if self._matches_query(query, el["name"])]
        cap = getattr(grounder, "max_elements", None)
        capped = isinstance(cap, int) and len(ocr_elements) >= cap
        reason = "truncated" if capped else "ambiguous" if len(exact) > 1 else "exact" if exact else "missing"
        trace("OS", "target_probe", "OCR label probe", meta={
            "resolution": "ocr", "reason": reason, "cropped": bool(bounds), "truncated": capped,
            "scan_ms": int((time.monotonic() - started) * 1000), "exact_count": len(exact)})
        if capped or len(exact) != 1:
            return None
        best = exact[0]
        return {
            "name": str(best["name"]),
            "control_type": "Text (OCR)",
            "x": int(best["x"]),
            "y": int(best["y"]),
        }

    def set_grounding(self, snapshot: Optional[GroundingSnapshot]) -> None:
        """Bind the numbered element map that the model saw on the latest screenshot."""
        self.grounding = snapshot
        self._observation_invalid = False
        self._grounding_dirty = False

    def invalidate_observation(self):
        self.grounding = None
        self._observation_invalid = True
        self.reset_input_binding()

    def _check_context(self):
        snap = self.grounding
        if self._observation_invalid:
            raise SafetyViolation("No valid screen observation. Refresh the frame first.")
        if snap is not None and snap.context is not None:
            if (snap.age_s() > _GROUNDING_MAX_AGE_S
                    or (snap.document_valid is not None and not snap.document_valid())
                    or context_key(self.controller.get_active_window()) != snap.context):
                self.invalidate_observation()
                raise SafetyViolation("Stale screen: window, document or display changed. Inspect again.")

    _CONTAINER_CONTROL_TYPES = frozenset({"Document", "Pane", "Group", "Custom", "Window", ""})
    _WRAPPER_CONTROL_TYPES = frozenset({"Text", "Image", "Group", "Pane", "Custom"})

    @staticmethod
    def _matches_query(query: str, label: str) -> bool:
        # Fuzzy ranking helps discovery, but "Save" and "Save As" are different actions.
        return bool(query.strip()) and " ".join(query.casefold().split()) == " ".join(label.casefold().split())

    @staticmethod
    def _matches_row_prefix(query: str, label: str) -> bool:
        """True when a composite row label starts with the exact query followed by a metadata delimiter.

        Matches WhatsApp/Mail/Settings rows like 'Yash, 8:01 PM, Hello' or 'Colors, Accent color...'
        while strictly rejecting word-continuation phrases like 'Save As' or 'Continue with Google'.
        """
        q = " ".join(str(query or "").casefold().split())
        lab = " ".join(str(label or "").casefold().split())
        if len(q) < 2 or not lab.startswith(q) or len(lab) == len(q):
            return False
        rest = lab[len(q):]
        return any(rest.startswith(sep) for sep in (", ", " · ", " | ", " - ", " — ", ": "))

    @classmethod
    def _hit_matches(cls, target: GroundedElement, chain: List[Dict[str, Any]]) -> bool:
        want = target.name.strip().casefold()
        if not want:
            return False
        if chain and target.dialog != (chain[0].get("dialog") or ""):
            return False
        for node in chain:
            kind = node.get("control_type")
            label = str(node.get("name") or "").strip().casefold()
            if kind in {"Window", "Document", "Dialog"}:
                break
            if node.get("enabled") is False:
                return False
            if label == want and (kind == target.control_type or target.source in {"ocr", "cdp"}):
                if target.automation_id and target.automation_id != node.get("automation_id"):
                    return False
                return True
            if kind == "Text" and target.control_type == "Hyperlink" and label and not target.automation_id:
                if label == want or (len(label) >= 6 and want.startswith(label + " | ")):
                    return True
            # A different actionable child wins over any matching ancestor;
            # walk through non-actionable layout wrappers (WinUI 3 Group/Pane/Custom, Text, Image).
            if kind not in cls._WRAPPER_CONTROL_TYPES:
                return False
        return False

    @classmethod
    def _control_identity(cls, chain):
        # Ignore help text, hover decoration, and non-actionable layout wrappers
        # (WinUI 3 / WebView2 / Electron Group, Pane, Custom) when locating the closest action.
        for node in chain:
            kind = node.get("control_type")
            if kind in {"Document", "Window", "Dialog"}:
                break
            if kind not in cls._WRAPPER_CONTROL_TYPES:
                return (kind, str(node.get("name") or "").strip().casefold(), node.get("automation_id") or "")
        if chain and chain[0].get("control_type") in {"Text", "Image"}:
            return (chain[0]["control_type"], chain[0].get("name"), "")
        return None

    @classmethod
    def _is_container_hit(cls, chain: List[Dict[str, Any]], active_title: str) -> bool:
        """True when ElementFromPoint resolved only a non-dialog layout container (e.g. WinUI 3 Group/Pane or browser Document)."""
        if not chain:
            return False
        if chain[0].get("dialog"):
            return False
        if cls._is_foreground_doc_hit(chain, active_title):
            return True
        top_ct = str(chain[0].get("control_type", "") or "").strip()
        return top_ct in cls._CONTAINER_CONTROL_TYPES and cls._control_identity(chain) is None

    @staticmethod
    def _same_location(first, second):
        if not second or any(first.get(k) != second.get(k) for k in ("name", "control_type")):
            return False
        if any((first.get(k) or "") != (second.get(k) or "") for k in ("automation_id", "dialog")):
            return False
        if second.get("enabled") is False:
            return False
        if first.get("runtime_id") and tuple(first["runtime_id"]) != tuple(second.get("runtime_id") or ()):
            return False
        # Allow only small layout jitter within both rectangles.
        for axis, size in (("x", "width"), ("y", "height")):
            margin = min(first.get(size, 0), second.get(size, 0)) / 4
            if abs(first[axis] - second[axis]) > min(5, margin):
                return False
        return True

    def _guard_slider_click(self, nx: float, ny: float, *, initial=None, target=None) -> None:
        """Refuse raw or grounded clicks on Slider controls; require set_slider instead."""
        if target is not None and getattr(target, "control_type", None) == "Slider":
            hint = target.id if getattr(target, "id", 0) else target.name
            raise SafetyViolation(
                f"Cannot click slider {target.name!r}; use set_slider(element={hint!r}, value=...) instead."
            )
        if self.grounding is not None:
            for el in self.grounding.elements:
                if (el.control_type == "Slider"
                        and abs(float(nx) - float(el.x)) <= float(el.width) / 2.0
                        and abs(float(ny) - float(el.y)) <= float(el.height) / 2.0):
                    hint = el.id if el.id else el.name
                    raise SafetyViolation(
                        f"Cannot click inside slider {el.name!r} bounds; use set_slider(element={hint!r}, value=...) instead."
                    )
        if initial:
            for node in initial:
                kind = node.get("control_type")
                if kind in {"Document", "Window", "Dialog"}:
                    break
                if kind == "Slider":
                    label = str(node.get("name") or "Slider")
                    raise SafetyViolation(
                        f"Cannot click slider {label!r}; use set_slider(element={label!r}, value=...) instead."
                    )

    def _set_slider(self, params: Dict[str, Any]) -> Dict[str, Any]:
        raw_el = params.get("element")
        raw_val = params.get("value")
        if isinstance(raw_val, bool) or not isinstance(raw_val, (int, float)):
            raise SafetyViolation("set_slider 'value' must be a number.")
        requested = float(raw_val)
        if not math.isfinite(requested):
            raise SafetyViolation("set_slider 'value' must be a finite number.")
        if raw_el is None or (isinstance(raw_el, str) and not raw_el.strip()):
            raise SafetyViolation("set_slider 'element' cannot be empty.")

        active = self.controller.get_active_window()
        active_title = str(active.get("title", "") or "")
        active_hwnd = int(active.get("hwnd") or 0)
        target_dict: Optional[Dict[str, Any]] = None

        elem_id: Optional[int] = None
        if isinstance(raw_el, int) and not isinstance(raw_el, bool):
            elem_id = raw_el
        elif isinstance(raw_el, str) and raw_el.strip().lstrip("#").isdigit():
            elem_id = int(raw_el.strip().lstrip("#"))

        if elem_id is not None and self.grounding is not None:
            el = self.grounding.get(elem_id)
            if el is None:
                raise SafetyViolation(f"Slider [{elem_id}] is not in the latest UI element table.")
            if el.control_type != "Slider":
                raise SafetyViolation(f"Element [{el.id}] {el.name!r} is a {el.control_type}, not a Slider.")
            if not el.enabled:
                raise SafetyViolation(f"Slider [{el.id}] {el.name!r} is disabled.")
            if self.grounding.hwnd and active_hwnd != self.grounding.hwnd:
                raise SafetyViolation("Foreground window changed since the element map was built; inspect again.")
            target_dict = vars(el)
        else:
            query = str(raw_el).strip()
            match = self.ui_inspector.resolve_element(query=query, control_type="Slider")
            if match is None:
                candidates = self.ui_inspector.find_ui_elements(query=query, control_type="Slider", limit=12)
                exact = [c for c in candidates if self._matches_query(query, c.get("name", ""))]
                if len(exact) == 1:
                    match = exact[0]
            if match is None or match.get("control_type") != "Slider":
                raise SafetyViolation(f"No visible Slider matching {query!r} found in active window.")
            target_dict = match

        target_name = str(target_dict.get("name") or raw_el)
        rv = self.ui_inspector.set_slider_value(target_dict, requested)
        actual_raw = rv.get("actual")
        actual = float(actual_raw) if isinstance(actual_raw, (int, float)) and not isinstance(actual_raw, bool) else None
        minimum = rv.get("minimum")
        maximum = rv.get("maximum")

        if rv.get("error") or not rv.get("supported", True) or rv.get("out_of_range"):
            err = str(rv.get("error") or f"Could not set slider {target_name!r} to {requested:g}.")
            self.safety.log_action("set_slider", err, ok=False)
            trace("OS", "set_slider", err, level="warn", meta={
                "tool": "set_slider", "element_name": target_name,
                "requested": requested, "actual": actual, "verified": False,
            })
            return {
                "ok": False,
                "action": "set_slider",
                "verified": False,
                "requested": requested,
                "actual": actual,
                "minimum": minimum,
                "maximum": maximum,
                "element_name": target_name,
                "control_type": "Slider",
                "error": err,
                "active_window": active_title,
            }

        span = abs(float(maximum) - float(minimum)) if minimum is not None and maximum is not None else 100.0
        tolerance = max(0.05, min(0.5, span * 0.005)) if span < 10.0 else max(0.5, span * 0.005)
        verified = actual is not None and abs(actual - requested) <= tolerance
        if verified:
            detail = f"Set slider {target_name!r} to {actual:g} (requested {requested:g})"
            self.safety.log_action("set_slider", detail, ok=True)
            trace("OS", "set_slider", detail, level="ok", meta={
                "tool": "set_slider", "element_name": target_name,
                "requested": requested, "actual": actual, "verified": True,
            })
            return {
                "ok": True,
                "action": "set_slider",
                "verified": True,
                "requested": requested,
                "actual": actual,
                "minimum": minimum,
                "maximum": maximum,
                "element_name": target_name,
                "control_type": "Slider",
                "detail": detail,
                "active_window": active_title,
            }

        actual_str = f"{actual:g}" if actual is not None else "unknown"
        err = f"Slider {target_name!r} read back {actual_str} instead of requested {requested:g}."
        self.safety.log_action("set_slider", err, ok=False)
        trace("OS", "set_slider", err, level="warn", meta={
            "tool": "set_slider", "element_name": target_name,
            "requested": requested, "actual": actual, "verified": False,
        })
        return {
            "ok": False,
            "action": "set_slider",
            "verified": False,
            "requested": requested,
            "actual": actual,
            "minimum": minimum,
            "maximum": maximum,
            "element_name": target_name,
            "control_type": "Slider",
            "error": err,
            "active_window": active_title,
        }

    def _press_guard(self, nx, ny, target=None, hwnd=None):
        """Bind a click to this window and point, then recheck after hover."""
        if hwnd is None:
            hwnd = self.controller.get_active_window().get("hwnd")
        initial = self.ui_inspector.elements_at_point(nx, ny)
        self._guard_slider_click(nx, ny, initial=initial, target=target)
        if target is None and self.grounding and self.grounding.hwnd and self.grounding.hwnd != hwnd:
            raise SafetyViolation("Window changed since the screenshot. Inspect again.")

        # Bind raw clicks to a known control only when both the last sent
        # rectangle and a live hit agree. Never snap to a nearby guess.
        if target is None and self.grounding is not None:
            if initial and initial[0].get("dialog") and not self.grounding.dialog_visible:
                raise SafetyViolation("A new dialog covers the displayed controls. Inspect again.")
            under_point = [el for el in self.grounding.elements
                           if abs(el.x - nx) < el.width / 2 and abs(el.y - ny) < el.height / 2]
            container_confirmed = None
            if (self._control_identity(initial) is None and len(under_point) == 1
                    and under_point[0].source == "uia" and self.grounding.hwnd == hwnd
                    and self.grounding.age_s() <= _GROUNDING_MAX_AGE_S):
                # A loading dialog can briefly expose only its container, or a WinUI 3 / WebView2
                # card can always report an inner Group/Pane wrapper to ElementFromPoint.
                # Probe again before moving, so hover cannot supply the first identity.
                self.safety.sleep_interruptible(0.09)
                initial = self.ui_inspector.elements_at_point(nx, ny)
                if not self._hit_matches(under_point[0], initial):
                    active_title = str(self.controller.get_active_window().get("title", "") or "")
                    if self._is_container_hit(initial, active_title):
                        fresh = self.ui_inspector.scan_elements(timeout_s=TARGET_SCAN_SECONDS)
                        if any(self._same_location(vars(under_point[0]), e) for e in fresh):
                            container_confirmed = under_point[0]
                    if container_confirmed is None:
                        raise SafetyViolation("Cannot confirm the displayed control. Inspect again.")
            matches = [el for el in under_point if self._hit_matches(el, initial)]
            if len(matches) == 1:
                target = matches[0]
            elif container_confirmed is not None:
                target = container_confirmed
            elif (self.grounding.dialog_visible or any(el.control_type in {
                    "Button", "Hyperlink", "Edit", "MenuItem", "TabItem", "CheckBox",
                    "ListItem", "DataItem", "TreeItem", "RadioButton"
            } for el in under_point)):
                trace("OS", "click_guard", "Displayed target is covered or changed", level="warn",
                      meta={"reason": "hit_conflict", "matches": len(matches)})
                raise SafetyViolation("Displayed control is covered or changed. Inspect the current dialog.")
            if target and target.control_type == "CheckBox":
                raise SafetyViolation(f"Use click_id({target.id}) for this checkbox so its state can be verified.")

        def verify(actual=None):
            self._check_context()
            if self.controller.get_active_window().get("hwnd") != hwnd:
                raise SafetyViolation("Window changed before click. Inspect again.")
            x, y = actual or (nx, ny)
            chain = self.ui_inspector.elements_at_point(x, y)
            before = self._control_identity(initial)
            after = self._control_identity(chain)
            if before and before != after and after is None:
                # Hover can briefly remove the accessibility node during a repaint.
                # Only proceed when the original identity returns at the same point.
                self.safety.sleep_interruptible(0.09)
                chain = self.ui_inspector.elements_at_point(x, y)
                after = self._control_identity(chain)
            if actual is not None:
                # More than one pixel of drift requires an interior point and a fresh hit.
                if (not target or abs(x - target.x) >= target.width / 2
                        or abs(y - target.y) >= target.height / 2 or not self._hit_matches(target, chain)):
                    raise SafetyViolation("Cursor moved away from the verified control.")
            if before != after:
                active_title = str(self.controller.get_active_window().get("title", "") or "")
                materialized_intended = (
                    before is None
                    and target is not None
                    and self._hit_matches(target, chain)
                    and (not initial or (
                        (initial[0].get("dialog") or "") == target.dialog
                        and initial[0].get("control_type") != "Dialog"
                        and self._is_container_hit(initial, active_title)
                    ))
                )
                same_target = (target and self._hit_matches(target, initial)
                               and self._hit_matches(target, chain)) or materialized_intended
                id_changed = before and after and before[2] and after[2] and before[2] != after[2]
                if not same_target or id_changed:
                    trace("OS", "click_guard", "Hover changed the target", meta={
                        "x": x, "y": y, "before_role": before[0] if before else None,
                        "after_role": after[0] if after else None, "automation_id_changed": bool(id_changed),
                        "label_changed": bool(before and after and before[1] != after[1]),
                    })
                    raise SafetyViolation("Target changed during hover. Inspect again.")
            if target is None:
                if after and after[1]:
                    return
                if self._screen is None or not self._screen.unchanged_detail(nx, ny):
                    trace("OS", "click_guard", "Unconfirmed visual target", meta={
                        "x": nx, "y": ny, "role": chain[0].get("control_type") if chain else None,
                        "has_screen": self._screen is not None,
                    })
                    raise SafetyViolation("Cannot verify coordinate target. Use a named or numbered control.")
                return
            if self._hit_matches(target, chain):
                if target.control_type == "CheckBox":
                    node = next((n for n in chain if n.get("control_type") == "CheckBox"), {})
                    if ((target.runtime_id and tuple(node.get("runtime_id") or ()) != target.runtime_id)
                            or (target.state and node.get("state") and node["state"] != target.state)):
                        raise SafetyViolation("Checkbox changed before the press. Inspect its current state.")
                return
            if target.dialog or (chain and chain[0].get("dialog")):
                raise SafetyViolation("Active dialog changed or covers the intended target.")
            if chain and chain[0].get("control_type") not in {"Document", "Pane", "Group", "Custom"}:
                raise SafetyViolation("Different control under cursor. Inspect again.")
            if target.source in {"ocr", "cdp"}:
                fresh = self._resolve_via_ocr(target.name)
                if fresh and fresh["name"].casefold() == target.name.casefold() and (
                    abs(fresh["x"] - nx) <= 2 and abs(fresh["y"] - ny) <= 2
                ):
                    return
            else:
                fresh = self.ui_inspector.scan_elements(timeout_s=TARGET_SCAN_SECONDS)
                title = self.controller.get_active_window().get("title", "")
                can_rescan = not chain or self._is_container_hit(chain, title)
                if can_rescan and any(self._same_location(vars(target), e)
                                      and (target.control_type != "CheckBox" or not target.state
                                           or target.state == e.get("state")) for e in fresh):
                    return
            raise SafetyViolation("Could not confirm the target after hover. Inspect again.")

        return verify

    @staticmethod
    def _media_title(label: str) -> str:
        """Some accessible link names append a spoken duration to the visible title."""
        return re.sub(r"\s+(?:\d+ hours?,?\s+)?\d+ minutes?,?\s+\d+ seconds?$", "",
                      " ".join(label.casefold().split()))

    def _prepare_named_click(self, query, match, hwnd, tool):
        if not self._matches_query(query, match["name"]):
            raise SafetyViolation("Only a fuzzy label match was found. Inspect and use the exact label or id.")
        target = GroundedElement(
            0, match["name"], match["control_type"], match["x"], match["y"],
            match.get("width", 0), match.get("height", 0),
            source="ocr" if match["control_type"] == "Text (OCR)" else "uia",
            automation_id=match.get("automation_id", ""), dialog=match.get("dialog", ""),
            runtime_id=tuple(match.get("runtime_id") or ()), state=match.get("state", ""),
        )
        nx, ny = target.x, target.y
        probes = self._bbox_probe_points(target) if target.source == "uia" else []
        if probes:
            self.controller.clear_hud(nx, ny)
            center = self.ui_inspector.elements_at_point(nx, ny)
            if center and (center[0].get("control_type") == "Dialog"
                           or (center[0].get("dialog") or "") != target.dialog):
                raise SafetyViolation("Active dialog changed or covers the intended target.")
        preferred = self._preferred_point(target, hwnd, after_scroll=tool == "scroll_until_visible")
        if preferred:
            nx, ny = preferred
        elif probes and not self._hit_matches(target, center):
            for x, y in probes:
                if self._hit_matches(target, self.ui_inspector.elements_at_point(x, y)):
                    nx, ny = x, y
                    break
        self._notify_point(nx, ny, tool)
        return nx, ny, self._press_guard(nx, ny, target, hwnd)

    def reset_click_history(self):
        self._click_history = {}

    def _target_key(self, target, hwnd):
        snap = self.grounding
        return (hwnd, snap.context if snap else None, snap.current_url if snap else "",
                target["control_type"], target["name"], target.get("dialog", ""),
                target.get("automation_id", ""), tuple(target.get("runtime_id") or ()))

    def _preferred_point(self, el, hwnd, *, after_scroll=False):
        """Only refine a UIA point inside the original target, with a fresh live hit."""
        if el.source != "uia" or el.control_type not in {"Hyperlink", "CheckBox"}:
            return None
        key = self._target_key(vars(el), hwnd)
        used, retry_state = self._click_history.get(key, ([], None))
        if used and el.control_type == "CheckBox" and (not retry_state or retry_state != el.state):
            raise _RetryBlocked("Checkbox already pressed. Verify its current state before another press.")
        if len(used) >= 2:
            raise _RetryBlocked("Control already tried at distinct points. Inspect the result or ask the user.")
        reference = None
        if isinstance(self._screen, ScreenCapture):
            reference = self._screen._grab_pil().convert("L") if after_scroll else self._screen.reference
        choices = visual_points(reference, el)
        if used:
            choices.extend([(el.x, el.y), *self._bbox_probe_points(el)])
        for x, y in choices:
            if any(abs(x - px) < 2 and abs(y - py) < 2 for px, py in used):
                continue
            if abs(x - el.x) >= el.width / 2 or abs(y - el.y) >= el.height / 2:
                continue
            if self._hit_matches(el, self.ui_inspector.elements_at_point(x, y)):
                return x, y
        if used:
            raise _RetryBlocked("No other verified point on this control. Inspect the screen before retrying.")
        return None

    @staticmethod
    def _bbox_probe_points(el: GroundedElement) -> List[Tuple[float, float]]:
        """Return alternate interior points inside wide/tall elements in case the center is occluded (e.g. by FLUX HUD)."""
        pts: List[Tuple[float, float]] = []
        nx, ny = float(el.x), float(el.y)
        if el.control_type == "CheckBox":
            # Tiny native controls can be smaller than the wide-row thresholds.
            # Keep probes strictly inside the control at every display scale.
            for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                x, y = nx + dx * el.width / 4, ny + dy * el.height / 4
                if 0 < x < 1000 and 0 < y < 1000:
                    pts.append((x, y))
        if el.width >= 60:
            dx = max(20.0, min(el.width * 0.34, el.width / 2.0 - 8.0))
            pts.append((max(1.0, nx - dx), ny))
            pts.append((min(999.0, nx + dx), ny))
            # Wide rows often have an independent preview, icon and trailing actions.
            # Probe the remaining interior columns, still requiring the exact row hit.
            if el.width >= 200 and el.control_type in {"ListItem", "DataItem", "TreeItem", "Hyperlink"}:
                for fraction in (-0.20, 0.20, -0.42, 0.42):
                    px = nx + el.width * fraction
                    if 0 < px < 1000:
                        pts.append((px, ny))
        if el.height >= 45:
            dy = max(14.0, min(el.height * 0.32, el.height / 2.0 - 6.0))
            pts.append((nx, max(1.0, ny - dy)))
            pts.append((nx, min(999.0, ny + dy)))
        return pts

    @staticmethod
    def _is_foreground_doc_hit(chain: List[Dict[str, Any]], active_title: str) -> bool:
        """True when ElementFromPoint only resolved the browser's own Document/Pane container instead of a child node."""
        if not chain or not active_title:
            return False
        top = chain[0]
        ctype = str(top.get("control_type", "") or "").strip()
        if ctype not in {"Document", "Pane", "Window", ""}:
            return False
        top_name = str(top.get("name", "") or "").strip().casefold()
        if not top_name:
            return False
        title_cf = active_title.strip().casefold()
        # e.g. top_name="(1448) musicmusic - YouTube", active_title="(1448) musicmusic - YouTube - Google Chrome"
        return top_name in title_cf or title_cf.startswith(top_name)

    def _resolve_grounded(self, raw_id: Any) -> Tuple[GroundedElement, float, float, str]:
        """Map an element number to fresh, verified click coordinates or raise SafetyViolation."""
        snap = self.grounding
        if snap is None or not len(snap):
            raise SafetyViolation("No numbered element map for the current screen. Use click_element or click(x, y).")
        if isinstance(raw_id, bool):
            raise SafetyViolation("id must be an element number.")
        el = snap.get(raw_id)
        if el is None:
            raise SafetyViolation(f"Element [{raw_id}] is not in the latest UI element table. Inspect the latest badges.")
        if snap.dialog_visible and not el.dialog:
            raise SafetyViolation("Control is outside the active dialog.")
        if not el.enabled:
            raise SafetyViolation("Disabled control. Inspect the current dialog.")
        if snap.age_s() > _GROUNDING_MAX_AGE_S:
            raise SafetyViolation("Element map is stale; re-observe the screen before clicking by id.")
        active = self.controller.get_active_window()
        if snap.hwnd and int(active.get("hwnd") or 0) != snap.hwnd:
            raise SafetyViolation(
                "Foreground window changed since the element map was built; re-observe before clicking by id."
            )
        if self._grounding_dirty:
            raise SafetyViolation("Element map already used. Re-observe before clicking by id.")
        active_title = str(active.get("title", "") or "")

        nx, ny = float(el.x), float(el.y)
        self.controller.clear_hud(nx, ny)
        # 1) Exact hit-test: is the intended element really the topmost thing at that pixel?
        hit_fn = getattr(self.ui_inspector, "elements_at_point", None)
        chain = hit_fn(nx, ny) if callable(hit_fn) else []
        if chain and (chain[0].get("control_type") == "Dialog" or (chain[0].get("dialog") or "") != el.dialog):
            raise SafetyViolation(f"Element [{el.id}] is no longer under its expected position. Inspect the dialog.")
        preferred = self._preferred_point(el, snap.hwnd)
        if preferred:
            return el, *preferred, "verified by hit-test (interior point)"
        if chain:
            if self._hit_matches(el, chain):
                return el, nx, ny, "verified by hit-test"

            # 1b) If the center of a wide/tall element (e.g. YouTube video card) is covered by FLUX HUD
            #     or hits an inner container, try unobstructed interior points inside the same element box.
            if callable(hit_fn):
                for px, py in self._bbox_probe_points(el):
                    alt_chain = hit_fn(px, py) or []
                    if alt_chain and self._hit_matches(el, alt_chain):
                        return el, px, py, "verified by hit-test (unobstructed offset)"

            # 1c) Chromium/Edge/WinUI 3/WebView2 ElementFromPoint sometimes returns the page's own Document
            #     or an inner Group/Pane container instead of the child control. Only in that case (no dialog
            #     and no different actionable control), fall through to Step 2 instead of falsely rejecting.
            container_hit = self._is_container_hit(chain, active_title)
            if not container_hit:
                if el.source in {"ocr", "cdp"}:
                    top_ct = str(chain[0].get("control_type", "") or "").strip()
                    if top_ct in {"Document", "Pane", "Custom", "Group"}:
                        return el, nx, ny, f"grounded via {el.source}"
                # Distinguish a different native window from a conflicting UIA
                # child inside the intended window before planning recovery.
                self.controller.validate_pointer_target(nx, ny)
                found = next((str(n.get("name") or n.get("control_type") or "") for n in chain if n.get("name")), "")
                raise SafetyViolation(
                    f"Element [{el.id}] {el.name!r} is no longer under its expected position"
                    + (f" (found {found!r} there)" if found else "")
                    + ". A popup may cover it or the page changed; re-observe."
                )

        # 2) Hit-test unavailable or returned generic browser Document: fall back to a fresh scan.
        fresh: List[Dict[str, Any]] = []
        scan = getattr(self.ui_inspector, "scan_elements", None)
        if callable(scan):
            try:
                fresh = scan(timeout_s=TARGET_SCAN_SECONDS) or []
            except Exception:
                fresh = []
        if fresh:
            same = [
                e for e in fresh
                if str(e.get("name", "")).strip().casefold() == el.name.strip().casefold()
                and str(e.get("control_type", "")) == el.control_type
                and e.get("enabled", True)
                and (not el.automation_id or el.automation_id == e.get("automation_id"))
                and el.dialog == (e.get("dialog") or "")
            ]
            if same:
                best = min(same, key=lambda e: (float(e["x"]) - nx) ** 2 + (float(e["y"]) - ny) ** 2)
                dist = ((float(best["x"]) - nx) ** 2 + (float(best["y"]) - ny) ** 2) ** 0.5
                if dist <= 2.0:
                    return el, float(best["x"]), float(best["y"]), "verified by rescan"
            if el.source in {"ocr", "cdp"}:
                return el, nx, ny, f"grounded via {el.source}"
            raise SafetyViolation(f"Element [{el.id}] {el.name!r} is no longer visible where expected; re-observe.")
        if el.source in {"ocr", "cdp"}:
            return el, nx, ny, f"grounded via {el.source}"
        raise SafetyViolation("Cannot verify this element. Re-observe the screen.")

    def _after_click(self, target, hwnd, nx, ny):
        evidence = self._read_control_change(target, hwnd)
        role = target["control_type"]
        if role in {"Hyperlink", "CheckBox"}:
            key = self._target_key(target, hwnd)
            points, _ = self._click_history.get(key, ([], None))
            self._click_history[key] = ((points + [(nx, ny)])[-2:], evidence.get("unchanged_state"))
        if role == "CheckBox" and not evidence.get("observed_state"):
            evidence["next_step"] = ("Checkbox state change unconfirmed. Inspect the current checked state. "
                                     "Do not claim success, submit, or blindly toggle it again.")
        return evidence

    def _read_control_change(self, target, hwnd):
        """Confirm a toggle/selection only on the same control in the same window."""
        old = target.get("state")
        if old not in {"on", "off", "selected", "unselected", "indeterminate"} or not hwnd:
            return {}
        try:
            if self.controller.get_active_window().get("hwnd") != hwnd:
                return {}
            checkbox = target["control_type"] == "CheckBox"
            if checkbox:
                self.safety.sleep_interruptible(0.12)
            fresh = self.ui_inspector.resolve_element(query=target["name"], control_type=target["control_type"])
            if not self._same_location(target, fresh) or self.controller.get_active_window().get("hwnd") != hwnd:
                return {}
            new = fresh.get("state")
            if checkbox and old == new:
                return {"unchanged_state": old}
            if (old, new) in {("on", "off"), ("off", "on"), ("unselected", "selected"),
                              ("indeterminate", "on"), ("indeterminate", "off")}:
                return {"previous_state": old, "observed_state": new, "control_hwnd": hwnd}
        except AbortRequested:
            raise
        except Exception:
            # A failed readback must not trigger a second press.
            pass
        return {}

    def _safe_focused_element(self, timeout_s: float = 0.12) -> Optional[Dict[str, Any]]:
        try:
            fe = self.ui_inspector.get_focused_element(timeout_s=timeout_s)
            return fe if isinstance(fe, dict) else None
        except Exception:
            return None

    def reset_input_binding(self):
        self._input_binding = None

    def observe_input_focus(self, hwnd):
        """Pin the initial destination before the model call, never while dispatching keys."""
        if self._input_binding is None:
            field = self._safe_focused_element()
            self._input_binding = (hwnd, self._field_identity(field))

    @staticmethod
    def _field_identity(field):
        if not field:
            return None
        runtime = tuple(field.get("runtime_id") or ())
        return (field.get("control_type"), str(field.get("name") or "").strip().casefold(),
                None if runtime else field.get("x"), None if runtime else field.get("y"),
                field.get("automation_id", ""), runtime)

    def _matches_field(self, target, field):
        if (target.get("is_password") or target["control_type"] != field["control_type"]
                or not self._matches_query(target["name"], field["name"])
                or (target.get("automation_id") and target["automation_id"] != field.get("automation_id"))):
            return False
        if target.get("runtime_id"):
            return tuple(target["runtime_id"]) == tuple(field.get("runtime_id") or ())
        return abs(target["x"] - field["x"]) <= 3 and abs(target["y"] - field["y"]) <= 3

    def _bind_shortcut_focus(self, hwnd):
        """Wait for a keyboard focus transition, never switch bindings mid-write."""
        self._input_binding = (hwnd, None)
        previous = None
        for delay in (0.08, 0.05, 0.07, 0.10, 0.15):
            self.safety.sleep_interruptible(delay)
            field = self._safe_focused_element()
            if not hwnd or self.controller.get_active_window().get("hwnd") != hwnd:
                return
            identity = self._field_identity(field)
            if (identity and previous == identity and field.get("editable") is True
                    and field.get("is_password") is False):
                self._input_binding = (hwnd, identity)
                return
            previous = identity

    def _bind_click(self, hwnd, field, *, target=None, point=None):
        # Never silently redirect a following type_text to an unrelated focused edit.
        matches = False
        if (field and field.get("control_type") in _TEXT_INPUT_TYPES
                and field.get("editable") is True and field.get("is_password") is False
                and hwnd and hwnd == self.controller.get_active_window().get("hwnd")):
            if target:
                matches = self._matches_field(target, field)
            elif point:
                matches = all(abs(a - b) <= 3 for a, b in zip(point, (field["x"], field["y"])))
                if self.grounding and self.grounding.hwnd == hwnd:
                    matches = any(
                        self._matches_field(vars(el), field)
                        and abs(point[0] - el.x) < el.width / 2 and abs(point[1] - el.y) < el.height / 2
                        for el in self.grounding.elements)
        self._input_binding = (hwnd, self._field_identity(field) if matches else None)
        return matches

    def _check_input(self):
        self.safety.check()
        hwnd = self.controller.get_active_window().get("hwnd")
        field = self._safe_focused_element()
        identity = self._field_identity(field)
        if (not hwnd or not identity or identity[0] not in _TEXT_INPUT_TYPES
                or not (identity[1] or identity[4]) or field.get("editable") is not True
                or field.get("is_password") is not False
                or re.search(r"\b(password|passcode|pin|otp|one.time (code|password)|verification code|"
                             r"security code|cvv|card number)\b", identity[1])):
            raise SafetyViolation("Cannot prove an editable, non-protected input. Focus the intended field first.")
        if (self.controller.get_active_window().get("hwnd") != hwnd
                or (self.grounding is not None and self.grounding.hwnd and self.grounding.hwnd != hwnd)
                or (self._input_binding is not None and self._input_binding != (hwnd, identity))):
            raise SafetyViolation("Input focus changed. Re-select the field before typing or submitting.")
        self.safety.check()
        self._input_binding = (hwnd, identity)

    def _type_checked(self, text, *, clear=False, submit=False):
        if len(text) > 4000:
            raise SafetyViolation("Text exceeds the input limit.")
        if clear:
            self._check_input()
            self.controller.hotkey(["ctrl", "a"])
            self._check_input()
            self.controller.press_key("backspace")
        self._check_input()
        count = self.controller.type_text(text, before_input=self._check_input)
        if submit:
            self._check_input()
            self.controller.press_key("enter")
        return count

    def _guard_keys(self, keys):
        combo = {str(k).strip().casefold() for k in keys}
        editing = {"enter", "return", "backspace", "bs", "delete", "del", "space"}
        modified = combo & {"ctrl", "control", "alt", "win", "windows", "super", "meta"}
        if (combo & editing or combo & {"ctrl", "control"} and combo & {"a", "v", "x", "z", "y"}
                or "shift" in combo and "insert" in combo
                or not modified and any(len(k) == 1 or k in {"slash", "comma", "period", "minus", "equal",
                                                             "semicolon"} for k in combo)):
            self._check_input()
        elif "tab" in combo or combo & {"win", "windows", "super", "meta"} or (
                modified and combo & {"l", "f", "n", "t", "w", "f4"}):
            self.reset_input_binding()

    def _notify_point(self, nx: float, ny: float, tool: str) -> None:
        self.controller.clear_hud(nx, ny)
        if self.on_action_point:
            try:
                self.on_action_point(float(nx), float(ny), tool)
            except Exception:
                pass

    def _grab_gray(self) -> Optional[Any]:
        """Small grayscale frame for before/after effect checks, or None when no screen is attached."""
        if self._screen is None:
            return None
        try:
            return _to_gray_small(self._screen._grab_pil())
        except Exception:
            return None

    def _scroll_target(self, target_window: str) -> Dict[str, Any]:
        target_window = str(target_window or "").strip()
        self.controller.recover_scroll_focus(target_window)
        active = self.controller.get_active_window()
        active_title = str(active.get("title", "")).strip()
        if active_title.casefold() == "flux hud":
            raise SafetyViolation("FLUX has focus. Focus the intended application before scrolling.")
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
        return active

    def _scroll_once(self, target_window: str, amount: int, nx: Any, ny: Any) -> Dict[str, Any]:
        active = self._scroll_target(target_window)
        active_title = active.get("title", "")
        if nx is None or ny is None or int(amount) == 0:
            raise SafetyViolation("Choose x,y inside the scrollable pane and a nonzero amount; no scroll input sent.")
        trace("OS", "scroll_attempt", "Sending wheel input to target pane",
              meta={"x": nx, "y": ny, "amount": amount, "active_window": active_title})
        self._notify_point(nx, ny, "scroll")

        before = self._grab_gray()
        if active.get("hwnd") != self.controller.get_active_window().get("hwnd"):
            raise SafetyViolation("Window changed before scrolling. Re-observe the target pane.")
        if before is None:
            moved = self.controller.scroll(int(amount), nx=nx, ny=ny)
            return {"moved": moved, "verified": None, "diff": None}

        # Fast wheel settings can move an entire viewport in two notches.
        # Keep an intermediate sample while there is still overlapping content.
        intermediate = None

        def sample_first():
            nonlocal intermediate
            self.safety.sleep_interruptible(_SCROLL_SETTLE_S)
            intermediate = self._grab_gray()

        moved = self.controller.scroll(int(amount), nx=nx, ny=ny, after_first=sample_first)
        # Let smooth-scrolling animations (Chrome, Edge, WinUI) finish before comparing frames.
        self.safety.sleep_interruptible(_SCROLL_SETTLE_S)
        after = self._grab_gray()
        diff = region_diff(before, after, float(nx), float(ny), radius=_SCROLL_VERIFY_RADIUS)
        if diff is None:
            return {"moved": moved, "verified": None, "diff": None}
        # A playing video, hover highlight or animation is not proof of scrolling.
        if self.controller.get_active_window().get("hwnd") != active.get("hwnd"):
            return {"moved": moved, "verified": None, "diff": diff}
        shifted = any(vertical_motion(before, sample, float(nx), float(ny), moved)
                      for sample in (after, intermediate)
                      if sample is not None and sample.shape == before.shape)
        verified = True if shifted else False if diff < _SCROLL_MOVED_DIFF else None
        return {"moved": moved, "verified": verified, "diff": diff}

    def _find_visible_match(self, query: str, control_type: str) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
        """Return (unambiguous_match, visible_candidates) for a label in the active window (UIA, then OCR)."""
        min_score = float(getattr(self.ui_inspector, "RESOLVE_MIN_SCORE", 55.0))
        candidates = [
            e for e in self.ui_inspector.find_ui_elements(query=query, control_type=control_type, limit=6)
            if score_element_match(e, query, control_type=control_type) >= min_score
        ]
        match = self.ui_inspector.resolve_element(query=query, control_type=control_type) if candidates else None
        if not candidates and not control_type:
            ocr_match = self._resolve_via_ocr(query)
            if ocr_match is not None:
                return ocr_match, [ocr_match]
        return match, candidates

    def _scroll_until_visible(self, params: Dict[str, Any]) -> Dict[str, Any]:
        query = str(params.get("query", "") or "").strip()
        if not query:
            raise SafetyViolation("scroll_until_visible 'query' cannot be empty.")
        control_type = str(params.get("control_type", "") or "").strip()
        direction = str(params.get("direction", "down") or "down").strip().lower()
        if direction not in {"down", "up"}:
            raise SafetyViolation("direction must be 'down' or 'up'.")
        raw_max = params.get("max_scrolls", 8)
        max_scrolls = max(1, min(15, int(8 if raw_max is None else raw_max)))
        notches = -_SCROLL_SEARCH_NOTCHES if direction == "down" else _SCROLL_SEARCH_NOTCHES
        want_click = bool(params.get("click", False))
        nx, ny = params.get("x"), params.get("y")
        target_window = str(params.get("target_window", "") or "")

        scrolls = 0
        scroll_hwnd = self._scroll_target(target_window).get("hwnd")
        boundary = False
        match, candidates = self._find_visible_match(query, control_type)
        while not candidates and scrolls < max_scrolls:
            info = self._scroll_once(target_window, notches, nx, ny)
            scrolls += 1
            if info["verified"] is None:
                self.safety.sleep_interruptible(_SCROLL_SETTLE_S)
            match, candidates = self._find_visible_match(query, control_type)
            if not candidates and info["verified"] is False:
                boundary = True
                break

        active = self.controller.get_active_window().get("title", "")
        if not candidates:
            why = "reached the end of the scrollable content" if boundary else f"after {scrolls} scrolls"
            return {
                "ok": False,
                "action": "scroll_until_visible",
                "error": f"{query!r} not found {why}. Check spelling, try direction='up', or search for it instead.",
                "scrolls": scrolls,
                "active_window": active,
            }

        if want_click and match is not None:
            mx, my, guard = self._prepare_named_click(query, match, scroll_hwnd, "scroll_until_visible")
            self.controller.click(
                mx, my, button="left", clicks=1,
                before_press=guard,
            )
            detail = (f"Scrolled {scrolls}x {direction}, found and clicked {match['name']!r} "
                      f"({match['control_type']}) at ({mx}, {my})")
            return {"ok": True, "action": "scroll_until_visible", "detail": detail, "found": True,
                    "control_type": match["control_type"], "element_name": match["name"],
                    **self._after_click(match, scroll_hwnd, mx, my),
                    "clicked": True, "x": mx, "y": my, "scrolls": scrolls, "active_window": active}

        preview = "; ".join(f"{c['name']!r} @ ({c['x']}, {c['y']})" for c in candidates[:4])
        detail = f"Scrolled {scrolls}x {direction}; {query!r} is now visible: {preview}"
        if want_click:
            detail += " — multiple similar matches, pick the right one with click_id on the next screenshot"
        first = match or candidates[0]
        return {"ok": True, "action": "scroll_until_visible", "detail": detail, "found": True, "clicked": False,
                "x": first["x"], "y": first["y"], "scrolls": scrolls, "candidates": candidates[:4],
                "active_window": active}

    def execute(self, tool_name: str, args: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        # Live copies share the activation lock and pending status with Vision.
        with self.browser.lock:
            return self._execute_locked(tool_name, args)

    def _execute_locked(self, tool_name, args):
        params = args if isinstance(args, dict) else {}
        name = str(tool_name).strip().lower()

        try:
            self.safety.check()
            if name == "windows_settings":
                response = self.windows_settings.execute(params)
                msg = str(
                    response.get("detail")
                    or response.get("error")
                    or response.get("reason")
                    or response.get("operation")
                    or "windows_settings"
                )
                self.safety.log_action(name, msg, ok=bool(response.get("ok")))
                return response
            if name == "setting_control":
                active_title = str((self.controller.get_active_window() or {}).get("title", "") or "")
                req = {"active_window": active_title, **params}
                response = self.settings.execute(req)
                msg = str(response.get("detail") or response.get("error") or "setting_control")
                self.safety.log_action(name, msg, ok=bool(response.get("ok")))
                return response
            if name == "browser_control":
                self._check_context()
                snapshot = self.grounding

                def guard():
                    self.safety.check()
                    if (snapshot is None or not snapshot.hwnd or not snapshot.context
                            or context_key(self.controller.get_active_window()) != snapshot.context):
                        raise SafetyViolation("Browser window changed.")
                    return True

                guard()
                response = self.browser.run(params, snapshot, guard)
                if params.get("operation") != "inspect":
                    self.invalidate_observation()
                self.safety.log_action(name, response.get("detail") or response["error"], ok=response["ok"])
                return response
            if name not in _NON_MUTATING_TOOLS:
                if self.browser.pending or ((self.browser.handoff or self.browser.completed)
                        and self.controller.get_active_window().get("hwnd") == self.browser.locked_hwnd):
                    raise SafetyViolation("Browser submission or user handoff locked. Inspect status only.")
                if (self.browser.enabled and self.grounding is not None and self.grounding.browser_stamp
                        and name in {"click", "click_id", "click_element", "right_click", "double_click",
                                     "drag", "type_text", "type_into_id", "press_key", "hotkey"}):
                    raise SafetyViolation("Use browser_control for the authorized document.")
                self.browser.refs.clear()
            if name in {"click", "double_click", "right_click", "click_id", "click_element", "type_into_id",
                        "type_text", "drag", "move", "scroll", "scroll_until_visible", "press_key", "hotkey",
                        "set_slider"}:
                self._check_context()
                if self.grounding is not None and self.grounding.window_title == "FLUX HUD":
                    raise SafetyViolation("FLUX HUD still has focus. List windows and focus the intended application first.")
            if name not in _NON_MUTATING_TOOLS and name not in {"click_id", "type_into_id"}:
                self._grounding_dirty = True
            if name in {"open_app", "open_url", "focus_window", "maximize_window"}:
                self.reset_input_binding()
            if name in {"click", "double_click", "click_id", "click_element", "type_into_id"}:
                input_hwnd = self.controller.get_active_window().get("hwnd")
                self._input_binding = (input_hwnd, None)
            if name == "click":
                nx, ny = params["x"], params["y"]
                button = str(params.get("button", "left"))
                clicks = int(params.get("clicks", 1))
                self._notify_point(nx, ny, name)
                px, py = self.controller.click(nx, ny, button=button, clicks=clicks, before_press=self._press_guard(nx, ny))
                detail = f"Clicked ({px}, {py}) [{button} x{clicks}]"

            elif name == "double_click":
                nx, ny = params["x"], params["y"]
                self._notify_point(nx, ny, name)
                px, py = self.controller.click(nx, ny, clicks=2, before_press=self._press_guard(nx, ny))
                detail = f"Double-clicked ({px}, {py})"

            elif name == "right_click":
                nx, ny = params["x"], params["y"]
                self._notify_point(nx, ny, name)
                px, py = self.controller.click(nx, ny, button="right", before_press=self._press_guard(nx, ny))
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
                info = self._scroll_once(
                    str(params.get("target_window", "")),
                    int(params["amount"]),
                    params.get("x"),
                    params.get("y"),
                )
                moved = int(info["moved"])
                direction = "up" if moved > 0 else "down"
                scroll_verified: Optional[bool] = info["verified"]
                if scroll_verified is True:
                    detail = f"Scrolled {direction} {abs(moved)} notches; content moved (diff={info['diff']:.1f})"
                elif scroll_verified is False:
                    detail = (
                        f"Wheel input sent {direction} ({abs(moved)} notches) but NO content movement detected — "
                        "the pane may already be at its scroll boundary, or the pointer is not over the scrollable pane"
                    )
                else:
                    detail = f"Wheel input sent {direction} ({abs(moved)} notches); content movement not yet verified"

            elif name == "type_text":
                text = str(params["text"])
                press_enter = bool(params.get("press_enter", False))
                count = self._type_checked(text, submit=press_enter)
                detail = f"Typed {count} chars" + (" + Enter" if press_enter else "")

            elif name == "press_key":
                self._guard_keys([params["key"]])
                key = self.controller.press_key(str(params["key"]))
                if self._input_binding is None:
                    self.observe_input_focus(self.controller.get_active_window().get("hwnd"))
                detail = f"Pressed {key}"

            elif name == "hotkey":
                keys = params["keys"]
                if not isinstance(keys, list):
                    raise SafetyViolation("hotkey 'keys' must be a list of strings.")
                self._guard_keys(keys)
                shortcut_hwnd = self.controller.get_active_window().get("hwnd")
                combo = self.controller.hotkey([str(k) for k in keys])
                if frozenset(combo) in ({"ctrl", "l"}, {"ctrl", "f"}):
                    self._bind_shortcut_focus(shortcut_hwnd)
                elif self._input_binding is None:
                    self.observe_input_focus(self.controller.get_active_window().get("hwnd"))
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

            elif name == "maximize_window":
                changed = self.controller.maximize_window(str(params["title"]).strip())
                detail = "Maximized foreground window" if changed else "Already maximized"

            elif name == "list_windows":
                windows = self.controller.list_windows()
                titles = [str(w["title"]) for w in windows]
                minimized = [str(w["title"]) for w in windows if w.get("minimized")]
                self.safety.log_action(name, f"{len(titles)} windows", ok=True)
                trace("OS", name, f"Listed {len(titles)} windows", level="ok", meta={"tool": name, "count": len(titles), "minimized": len(minimized)})
                res_lw: Dict[str, Any] = {
                    "ok": True,
                    "action": name,
                    "windows": titles,
                    "window_states": [{k: v for k, v in w.items() if k != "hwnd"} for w in windows],
                    "active_window": self.controller.get_active_window().get("title", ""),
                }
                if minimized:
                    res_lw["minimized_windows"] = minimized
                return res_lw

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
                truncated = self.ui_inspector.scan_truncated is True or len(elements) >= limit
                exact_count = sum(self._matches_query(query, e["name"]) for e in elements)
                detail = f"Found {len(elements)} UI elements" + (f" matching {query!r}" if query else "")
                self.safety.log_action(name, detail, ok=True)
                trace("OS", name, detail, level="ok", meta={"tool": name, "count": len(elements),
                      "exact_count": exact_count, "truncated": truncated, "query": query})
                return {
                    "ok": True,
                    "action": name,
                    "detail": detail,
                    "count": len(elements),
                    "scan_truncated": truncated,
                    "exact_count": exact_count,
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
                if (not match or not self._matches_query(query, match["name"])) and (
                        control_type.casefold() in {"", "hyperlink", "link"}):
                    # Never accept a partial title or select between duplicate links.
                    title = self._media_title(query)
                    if len(title) >= 12:
                        links = self.ui_inspector.find_ui_elements(query=title, control_type="Hyperlink", limit=32)
                        same = [e for e in links if e["control_type"] == "Hyperlink"
                                and self._media_title(e["name"]) == title]
                        if len(same) == 1 and len(links) < 32:
                            candidate = same[0]["name"]
                            if title in (query.casefold().strip(), candidate.casefold().strip()):
                                query, control_type = candidate, "Hyperlink"
                                match = self.ui_inspector.resolve_element(query=query, control_type=control_type)
                # Models may guess the wrong role. Only accept a unique exact label across roles.
                if (not match or not self._matches_query(query, match["name"])) and control_type.casefold() in {
                    "button", "hyperlink", "link", "menuitem", "tabitem", "listitem", "treeitem"
                }:
                    candidates = self.ui_inspector.find_ui_elements(query=query, limit=32)
                    exact = [e for e in candidates if self._matches_query(query, e["name"])]
                    if (len(exact) == 1 and len(candidates) < 32 and not self.ui_inspector.scan_truncated
                            and exact[0]["control_type"] in {"Button", "Hyperlink", "MenuItem", "TabItem", "ListItem", "TreeItem"}):
                        control_type = exact[0]["control_type"]
                        match = self.ui_inspector.resolve_element(query=query, control_type=control_type)
                # Composite rows (WhatsApp "Yash, 8:01 PM, ..." / Settings "Colors, Accent color...")
                # append metadata after a structured delimiter. Accept only when strictly unique.
                if (not match or not self._matches_query(query, match["name"])) and len(query) >= 2:
                    row_candidates = self.ui_inspector.find_ui_elements(query=query, control_type=control_type, limit=32)
                    if not row_candidates and control_type:
                        row_candidates = self.ui_inspector.find_ui_elements(query=query, limit=32)
                    # A dynamic page may finish loading between resolution and
                    # discovery. Use a newly visible exact label as a candidate,
                    # still requiring the independent location check below.
                    exact = [e for e in row_candidates if self._matches_query(query, e["name"])]
                    if (len(exact) == 1 and len(row_candidates) < 32 and not self.ui_inspector.scan_truncated
                            and (not control_type or control_type.casefold() == exact[0]["control_type"].casefold())):
                        match = exact[0]
                    row_matches = [
                        e for e in row_candidates
                        if (self._matches_row_prefix(query, e["name"])
                            or (e.get("control_type") in {"ListItem", "DataItem", "TreeItem"}
                                and matches_label(query, e["name"])))
                        and e.get("control_type") in {"ListItem", "TreeItem", "Button", "Hyperlink", "MenuItem", "TabItem", "DataItem"}
                    ]
                    if (len(row_matches) == 1 and len(row_candidates) < 32 and not self.ui_inspector.scan_truncated
                            and not exact):
                        query = row_matches[0]["name"]
                        control_type = row_matches[0]["control_type"]
                        match = self.ui_inspector.resolve_element(query=query, control_type=control_type)
                matched_via_ocr = False
                resolution = "uia"
                if not control_type and (not match or not self._matches_query(query, match["name"])):
                    # Partial matches like "Continue with ..." can hide an exact
                    # button beyond the tree scan budget. Never break a tie via OCR.
                    nearby = self.ui_inspector.find_ui_elements(query=query, limit=32)
                    ambiguous = len(nearby) >= 32 or any(self._matches_query(query, e["name"]) for e in nearby)
                    ocr_match = None if ambiguous else self._resolve_via_ocr(query)
                    resolution = "ocr"
                    if ocr_match and (nearby or match):
                        # OCR supplies a probe point only. Require an actionable
                        # exact hit there and verify that role again after hover.
                        chain = self.ui_inspector.elements_at_point(ocr_match["x"], ocr_match["y"])
                        identity = self._control_identity(chain)
                        if (not identity or identity[0] not in {"Button", "Hyperlink", "MenuItem", "TabItem"}
                                or not self._matches_query(query, identity[1])):
                            ocr_match = None
                        else:
                            resolution = "ocr+uia"
                            ocr_match["control_type"] = identity[0]
                            ocr_match["name"] = next(node["name"] for node in chain
                                                     if node.get("control_type") == identity[0])
                    if ocr_match is not None:
                        match = ocr_match
                        matched_via_ocr = True
                if match is None or not self._matches_query(query, match["name"]):
                    raw_avail = self.ui_inspector.find_ui_elements(query=query, control_type=control_type, limit=12)
                    if not raw_avail:
                        raw_avail = self.ui_inspector.find_ui_elements(query="", control_type="", limit=12)
                    truncated = self.ui_inspector.scan_truncated is True or len(raw_avail) >= 12
                    available = [
                        {
                            "name": e["name"],
                            "control_type": e["control_type"],
                            "x": e["x"],
                            "y": e["y"],
                        }
                        for e in raw_avail[:12]
                    ]
                    exact_count = sum(self._matches_query(query, e["name"]) for e in raw_avail)
                    reason = "ambiguous" if exact_count > 1 else "missing" if not exact_count else "unstable"
                    detail = f"No unambiguous visible UI element matching {query!r} found in active window; inspect candidates before acting."
                    self.safety.log_action(name, detail, ok=False)
                    trace(
                        "OS",
                        name,
                        detail,
                        level="warn",
                        meta={"tool": name, "reason": reason, "available_count": len(available),
                              "exact_count": exact_count, "truncated": truncated},
                    )
                    return {
                        "ok": False,
                        "action": name,
                        "detail": detail,
                        "error": detail,
                        "available_elements": available,
                        "target_status": reason,
                        "scan_truncated": truncated,
                        "recovery": ("Check active_window against the intended app. If different, use list_windows "
                                     "and focus_window first. Otherwise inspect the fresh numbered controls. "
                                     "Do not guess coordinates for this label."),
                        "active_window": self.controller.get_active_window().get("title", ""),
                    }

                after_window = self.controller.get_active_window()
                if before_window.get("hwnd") != after_window.get("hwnd"):
                    raise SafetyViolation("Foreground window changed while resolving the target; inspect the screen again.")
                if self.grounding is not None and self.grounding.dialog_visible and not match.get("dialog"):
                    raise SafetyViolation("Target is outside the displayed dialog. Inspect again.")
                if not matched_via_ocr:
                    refreshed = self.ui_inspector.resolve_element(query=query, control_type=control_type)
                    final_window = self.controller.get_active_window()
                    if final_window.get("hwnd") != before_window.get("hwnd") or not self._same_location(match, refreshed):
                        raise SafetyViolation("UI target changed during resolution; inspect again before clicking.")
                    match = refreshed
                if match["control_type"] == "Slider":
                    raise SafetyViolation(
                        f"Cannot click slider {match['name']!r}; use set_slider(element={match['name']!r}, value=...) instead."
                    )
                if match["control_type"] == "CheckBox" and clicks != 1:
                    raise SafetyViolation("Use a single checkbox press and verify its state.")
                nx, ny, guard = self._prepare_named_click(query, match, before_window.get("hwnd"), name)
                px, py = self.controller.click(
                    nx, ny, button="left", clicks=clicks,
                    before_press=guard,
                )
                fe = self._safe_focused_element(timeout_s=0.12)
                focus_match = self._bind_click(input_hwnd, fe, target=match)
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
                        "resolution": resolution,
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
                    **self._after_click(match, input_hwnd, nx, ny),
                    "active_window": self.controller.get_active_window().get("title", ""),
                    "focused_element": fe,
                    "focus_matched": focus_match,
                }

            elif name in {"click_id", "type_into_id"}:
                el, nx, ny, how = self._resolve_grounded(params.get("id"))
                if name == "type_into_id":
                    text = str(params["text"])
                    if el.control_type not in _TEXT_INPUT_TYPES:
                        raise SafetyViolation("Select an editable input before typing.")
                    if el.is_password:
                        raise SafetyViolation("Refusing to type into a password field. Ask the user to enter it themselves.")
                    button, clicks = "left", 1
                else:
                    if el.control_type == "Slider":
                        raise SafetyViolation(
                            f"Cannot click slider [{el.id}] {el.name!r}; use set_slider(element={el.id!r}, value=...) instead."
                        )
                    button = str(params.get("button", "left") or "left").strip().lower()
                    if button not in {"left", "right"}:
                        raise SafetyViolation("click_id button must be 'left' or 'right'.")
                    raw_clicks = params.get("clicks", 1)
                    clicks = max(1, min(2, int(1 if raw_clicks is None else raw_clicks)))
                    if el.control_type == "CheckBox" and clicks != 1:
                        raise SafetyViolation("Use a single checkbox press and verify its state.")
                self._grounding_dirty = True
                self._notify_point(nx, ny, name)
                px, py = self.controller.click(
                    nx, ny, button=button, clicks=clicks,
                    before_press=self._press_guard(nx, ny, el, self.grounding.hwnd or None),
                )
                detail = f"Clicked [{el.id}] {el.name!r} ({el.control_type}) at ({nx:g}, {ny:g}) [{how}]"
                if name == "type_into_id":
                    self.safety.sleep_interruptible(0.12)
                    self._bind_click(input_hwnd, self._safe_focused_element(), target=vars(el))
                    count = self._type_checked(text, clear=bool(params.get("clear_first")),
                                               submit=bool(params.get("press_enter")))
                    detail += f", typed {count} chars" + (" + Enter" if params.get("press_enter") else "")
                fe = self._safe_focused_element(timeout_s=0.12)
                if name == "click_id":
                    focus_match = self._bind_click(input_hwnd, fe, target=vars(el))
                self.safety.log_action(name, detail, ok=True)
                trace("OS", name, detail, level="ok", meta={
                    "tool": name, "element_id": el.id, "element_name": el.name,
                    "control_type": el.control_type, "x": nx, "y": ny, "verification": how,
                    "resolution": el.source,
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
                if name == "click_id":
                    result_ok["focus_matched"] = focus_match
                    result_ok.update(self._after_click(vars(el), input_hwnd, nx, ny))
                if fe is not None:
                    result_ok["focused_element"] = fe
                return result_ok

            elif name == "set_slider":
                return self._set_slider(params)

            elif name == "scroll_until_visible":
                res = self._scroll_until_visible(params)
                msg = res.get("detail") or res.get("error", "")
                self.safety.log_action(name, msg, ok=bool(res.get("ok")))
                trace("OS", name, msg, level="ok" if res.get("ok") else "warn",
                      meta={"tool": name, "scrolls": res.get("scrolls", 0), "query": params.get("query")})
                return res

            elif name == "take_screenshot":
                screen_cap = self._screen or ScreenCapture()
                self._screen = screen_cap
                raw_filename = params.get("filename")
                filename = str(raw_filename).strip() if raw_filename else None
                saved = screen_cap.save_screenshot(filename=filename)
                detail = f"Saved screenshot to {saved['path']} ({saved['width']}x{saved['height']})"
                self.safety.log_action(name, detail, ok=True)
                trace(
                    "OS",
                    name,
                    detail,
                    level="ok",
                    meta={
                        "tool": name,
                        "path": saved["path"],
                        "width": saved["width"],
                        "height": saved["height"],
                    },
                )
                return {
                    "ok": True,
                    "action": name,
                    "detail": detail,
                    "path": saved["path"],
                    "filename": saved["filename"],
                    "width": saved["width"],
                    "height": saved["height"],
                    "active_window": self.controller.get_active_window().get("title", ""),
                }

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
            if name in {"open_app", "focus_window", "maximize_window"}:
                active = self.controller.get_active_window()
                title = str(active.get("title", ""))
                hwnd = int(active.get("hwnd") or 0)
                if name == "focus_window":
                    result["focused_hwnd"] = hwnd
                    result["effect_verified"] = bool(hwnd and title and title == focused == result["active_window"])
                layout = self.controller.window_layout(hwnd)
                if isinstance(layout, dict):
                    expected = launched if name == "open_app" else focused if name == "focus_window" else ""
                    expected = expected.removesuffix(" (restored from minimized)")
                    if (expected and expected.casefold() == title.casefold()
                            and layout.get("compact") and layout.get("can_maximize")):
                        result["auto_maximized"] = self.controller.maximize_window(title, compact_only=True)
                        layout = self.controller.window_layout(hwnd)
                    result["window_layout"] = layout
                    trace("OS", "window_layout", "Checked target window after action", meta=layout)
            if name in _FOCUSED_ELEMENT_TOOLS:
                fe = self._safe_focused_element(timeout_s=0.12)
                if fe is not None:
                    result["focused_element"] = fe
                if name in {"click", "double_click"}:
                    result["focus_matched"] = self._bind_click(input_hwnd, fe, point=(nx, ny))
            if name == "scroll":
                result["effect_verified"] = scroll_verified is True
                result["wheel_notches"] = moved
                result["pane_diff"] = info["diff"]
                if scroll_verified is None:
                    result["verification_required"] = "Confirm content moved in the intended pane before claiming success. If unchanged, inspect target or scroll boundary."
                elif scroll_verified is False:
                    result["verification_required"] = "Content did not move: try a different point inside the scrollable pane, focus the pane, or accept that the boundary was reached."
            return result

        except AbortRequested as exc:
            self.safety.log_action(name, "Aborted", ok=False)
            stage = "mouse_takeover" if "mouse takeover" in str(exc).lower() else "safety_abort"
            trace("ERROR", stage, f"OS '{name}' aborted: {exc}", level="error", meta={"tool": name, "reason": str(exc)})
            raise
        except _RetryBlocked as exc:
            trace("OS", name, str(exc), level="warn", meta={"tool": name, "retry_blocked": True})
            return {"ok": False, "action": name, "retry_blocked": True, "error": str(exc),
                    "recovery": "RECOVERY HINT: Inspect a fresh frame for the expected effect. "
                                "Choose another method or ask the user if the result is unclear."}
        except (KeyError, TypeError, ValueError, SafetyViolation, RuntimeError) as exc:
            self.safety.log_action(name, str(exc), ok=False)
            trace("OS", name, f"{name} failed: {exc}", level="error", meta={"tool": name, "error": str(exc)})
            return {
                "ok": False,
                "action": name,
                "error": str(exc),
                "active_window": self.controller.get_active_window().get("title", ""),
            }
