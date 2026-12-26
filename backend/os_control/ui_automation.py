"""Fast, zero-dependency Windows UI Automation inspector using pure ctypes COM (IUIAutomation)."""

from __future__ import annotations

from collections import deque
import ctypes
from ctypes import wintypes
import os
import re
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
import uuid
from backend.os_control.intent import matches_label


# ---------------------------------------------------------------------------
# Win32 COM & UIAutomationCore constants (Windows SDK UIAutomationClient.h)
# ---------------------------------------------------------------------------

COINIT_MULTITHREADED = 0x0
CLSCTX_INPROC_SERVER = 0x1
S_OK = 0x00000000
S_FALSE = 0x00000001
RPC_E_CHANGED_MODE = 0x80010106

SM_CXSCREEN = 0
SM_CYSCREEN = 1

# A search result must remain reachable during resolution and press-time rescans.
TARGET_SCAN_SECONDS = 0.95

# UIA Property IDs for IUIAutomationCacheRequest::AddProperty
UIA_BoundingRectanglePropertyId = 30001
UIA_ControlTypePropertyId = 30003
UIA_NamePropertyId = 30005
UIA_IsKeyboardFocusablePropertyId = 30009
UIA_IsEnabledPropertyId = 30010
UIA_AutomationIdPropertyId = 30011
UIA_HelpTextPropertyId = 30013
UIA_IsPasswordPropertyId = 30019
UIA_IsOffscreenPropertyId = 30022

# UIA ControlType ID -> human-readable name
CONTROL_TYPE_NAMES: Dict[int, str] = {
    50000: "Button",
    50001: "Calendar",
    50002: "CheckBox",
    50003: "ComboBox",
    50004: "Edit",
    50005: "Hyperlink",
    50006: "Image",
    50007: "ListItem",
    50008: "List",
    50009: "Menu",
    50010: "MenuBar",
    50011: "MenuItem",
    50012: "ProgressBar",
    50013: "RadioButton",
    50014: "ScrollBar",
    50015: "Slider",
    50016: "Spinner",
    50017: "StatusBar",
    50018: "Tab",
    50019: "TabItem",
    50020: "Text",
    50021: "ToolBar",
    50022: "ToolTip",
    50023: "Tree",
    50024: "TreeItem",
    50025: "Custom",
    50026: "Group",
    50027: "Thumb",
    50028: "DataGrid",
    50029: "DataItem",
    50030: "Document",
    50031: "SplitButton",
    50032: "Window",
    50033: "Pane",
    50034: "Header",
    50035: "HeaderItem",
    50036: "Table",
    50037: "TitleBar",
    50038: "Separator",
    50039: "SemanticZoom",
    50040: "AppBar",
}

# Controls considered directly interactive / clickable
INTERACTIVE_CONTROL_TYPES = frozenset({
    "Button",
    "SplitButton",
    "Edit",
    "ComboBox",
    "MenuItem",
    "TabItem",
    "Hyperlink",
    "ListItem",
    "CheckBox",
    "RadioButton",
    "Document",
    "TreeItem",
    "DataItem",
    "Slider",
})

# Secondary types included when keyboard-focusable and named (e.g. ARIA web buttons/search)
FOCUSABLE_EXTRA_TYPES = frozenset({
    "Text",
    "Custom",
    "Group",
    "Image",
})

# Priority bonus per control type for ranking
CONTROL_TYPE_PRIORITY: Dict[str, float] = {
    "Edit": 12.0,
    "ComboBox": 12.0,
    "Button": 10.0,
    "SplitButton": 10.0,
    "Hyperlink": 8.0,
    "TabItem": 8.0,
    "MenuItem": 8.0,
    "CheckBox": 6.0,
    "RadioButton": 6.0,
    "ListItem": 5.0,
    "TreeItem": 5.0,
    "DataItem": 4.0,
    "Document": 4.0,
    "Slider": 4.0,
    "Text": 1.5,
    "Custom": 1.5,
    "Group": 1.0,
    "Image": 1.0,
}

# Friendly aliases for control_type parameter filtering
CONTROL_TYPE_FILTER_ALIASES: Dict[str, frozenset[str]] = {
    "button": frozenset({"button", "splitbutton"}),
    "btn": frozenset({"button", "splitbutton"}),
    "edit": frozenset({"edit", "combobox", "document"}),
    "input": frozenset({"edit", "combobox", "document"}),
    "textbox": frozenset({"edit", "combobox", "document"}),
    "search": frozenset({"edit", "combobox", "button"}),
    "searchbox": frozenset({"edit", "combobox"}),
    "link": frozenset({"hyperlink"}),
    "hyperlink": frozenset({"hyperlink"}),
    "tab": frozenset({"tabitem"}),
    "tabitem": frozenset({"tabitem"}),
    "menu": frozenset({"menuitem"}),
    "menuitem": frozenset({"menuitem"}),
    "checkbox": frozenset({"checkbox"}),
    "radio": frozenset({"radiobutton"}),
    "radiobutton": frozenset({"radiobutton"}),
    "list": frozenset({"listitem"}),
    "listitem": frozenset({"listitem"}),
    "combobox": frozenset({"combobox", "edit"}),
    "dropdown": frozenset({"combobox", "button", "splitbutton"}),
    "document": frozenset({"document", "edit"}),
    "text": frozenset({"text", "edit", "document"}),
    "slider": frozenset({"slider"}),
}

# Semantic query aliases for common UI targets across Chrome, YouTube, WhatsApp, VS Code, Explorer, Settings
QUERY_ALIASES: Dict[str, Tuple[str, ...]] = {
    "search": (
        "search",
        "search youtube",
        "address and search bar",
        "search or type web address",
        "search or enter web address",
        "find",
        "type here to search",
        "search box",
        "search bar",
        "filter",
    ),
    "search bar": (
        "search",
        "search youtube",
        "address and search bar",
        "search or type web address",
        "search box",
        "find",
    ),
    "search box": (
        "search",
        "search youtube",
        "address and search bar",
        "search bar",
        "find",
    ),
    "address bar": (
        "address and search bar",
        "address bar",
        "search or type web address",
        "search or enter address",
    ),
    "url bar": (
        "address and search bar",
        "address bar",
        "search or type web address",
    ),
    "play": ("play", "play (k)", "resume", "play/pause"),
    "pause": ("pause", "pause (k)", "play/pause"),
    "send": ("send", "send message", "submit", "post"),
    "message": ("type a message", "message", "write a message", "chat"),
    "close": ("close", "dismiss", "cancel"),
    "new tab": ("new tab", "open a new tab"),
    "back": ("back", "go back", "navigate back"),
    "forward": ("forward", "go forward"),
    "refresh": ("reload", "refresh", "reload this page"),
    "reload": ("reload", "refresh", "reload this page"),
    "settings": ("settings", "preferences", "customize and control"),
    "minimize": ("minimize",),
    "maximize": ("maximize", "restore"),
    "mute": ("mute", "mute (m)", "unmute"),
    "fullscreen": ("full screen", "full screen (f)", "fullscreen"),
    "login": ("log in", "login", "sign in", "signin"),
    "log in": ("log in", "login", "sign in", "signin"),
    "sign in": ("sign in", "signin", "log in", "login"),
    "signin": ("sign in", "signin", "log in", "login"),
    "signup": ("sign up", "signup", "create account", "register"),
    "sign up": ("sign up", "signup", "create account", "register"),
}

_INPUT_HINT_WORDS = frozenset({
    "search",
    "address",
    "url",
    "bar",
    "box",
    "input",
    "field",
    "type",
    "message",
    "find",
    "editor",
    "text",
    "query",
    "email",
    "password",
    "username",
})

_TOKEN_RE = re.compile(r"[a-z0-9]+", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Pure ctypes COM structures & function prototypes (Windows only)
# ---------------------------------------------------------------------------

class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def _make_guid(guid_str: str) -> _GUID:
    return _GUID.from_buffer_copy(uuid.UUID(guid_str).bytes_le)


CLSID_CUIAutomation = _make_guid("{FF48DBA4-60EF-4201-AA87-54103EEF594E}")
IID_IUIAutomation = _make_guid("{30CBE57D-D9D0-452A-AB13-7AC5AC4825EE}")

if os.name == "nt":
    # Private DLL handles so argtypes/restype never collide with other modules.
    _ole32 = ctypes.WinDLL("ole32")
    _ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    _ole32.CoInitializeEx.restype = ctypes.c_long
    _ole32.CoUninitialize.argtypes = []
    _ole32.CoUninitialize.restype = None
    _ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(_GUID),
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    _ole32.CoCreateInstance.restype = ctypes.c_long

    _oleaut32 = ctypes.WinDLL("oleaut32")
    _oleaut32.VariantClear.argtypes = [ctypes.c_void_p]
    _oleaut32.VariantClear.restype = ctypes.c_long
    _oleaut32.SysFreeString.argtypes = [ctypes.c_void_p]
    _oleaut32.SysFreeString.restype = None
    _oleaut32.SafeArrayGetLBound.argtypes = _oleaut32.SafeArrayGetUBound.argtypes = [
        ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(ctypes.c_long)]
    _oleaut32.SafeArrayGetElement.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_long), ctypes.c_void_p]
    _oleaut32.SafeArrayDestroy.argtypes = [ctypes.c_void_p]

    _user32 = ctypes.WinDLL("user32")
    _user32.GetForegroundWindow.argtypes = []
    _user32.GetForegroundWindow.restype = wintypes.HWND
    _user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    _user32.GetSystemMetrics.restype = ctypes.c_int
    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _user32.GetWindowRect.restype = wintypes.BOOL
    _user32.IsWindowVisible.argtypes = [wintypes.HWND]
    _user32.IsWindowVisible.restype = wintypes.BOOL
    _user32.IsIconic.argtypes = [wintypes.HWND]
    _user32.IsIconic.restype = wintypes.BOOL

    # Pre-built COM vtable method prototypes
    _PROTO_RELEASE = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)
    _PROTO_OUT_PTR = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
    _PROTO_ELEM_FROM_HWND = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, wintypes.HWND, ctypes.POINTER(ctypes.c_void_p)
    )
    _PROTO_ELEM_FROM_HWND_CACHE = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, wintypes.HWND, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
    )
    _PROTO_FOCUSED_CACHE = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
    )
    _PROTO_ADD_PROPERTY = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_int)
    _PROTO_WALK_ELEM = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
    )
    _PROTO_WALK_ELEM_CACHE = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
    )
    _PROTO_PROPERTY = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p)
    _PROTO_PATTERN_AS = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)
    )
    _PROTO_GET_INT = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int))
    _PROTO_GET_BOOL = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL))
    _PROTO_GET_DOUBLE = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_double))
    _PROTO_SET_DOUBLE = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_double)
    _PROTO_GET_BSTR = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
    _PROTO_GET_RECT = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(wintypes.RECT))
    _PROTO_ELEM_FROM_POINT = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, wintypes.POINT, ctypes.POINTER(ctypes.c_void_p)
    )
else:
    _ole32 = None
    _oleaut32 = None
    _user32 = None


def _vtable(ptr: ctypes.c_void_p):
    return ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]


def _com_release(ptr: Optional[ctypes.c_void_p]) -> None:
    if os.name != "nt" or not ptr or not ptr.value:
        return
    try:
        vt = _vtable(ptr)
        _PROTO_RELEASE(vt[2])(ptr)
    except Exception:
        pass


def _read_bstr_prop(elem_ptr: ctypes.c_void_p, slot: int) -> str:
    bstr = ctypes.c_void_p()
    vt = _vtable(elem_ptr)
    hr = _PROTO_GET_BSTR(vt[slot])(elem_ptr, ctypes.byref(bstr))
    if hr < 0 or not bstr.value:
        return ""
    try:
        return ctypes.wstring_at(bstr.value)
    finally:
        _oleaut32.SysFreeString(bstr)


def _read_int_prop(elem_ptr: ctypes.c_void_p, slot: int, default: int = 0) -> int:
    val = ctypes.c_int(default)
    vt = _vtable(elem_ptr)
    hr = _PROTO_GET_INT(vt[slot])(elem_ptr, ctypes.byref(val))
    return int(val.value) if hr >= 0 else default


def _read_bool_prop(elem_ptr: ctypes.c_void_p, slot: int, default: bool = False) -> bool:
    val = wintypes.BOOL(1 if default else 0)
    vt = _vtable(elem_ptr)
    hr = _PROTO_GET_BOOL(vt[slot])(elem_ptr, ctypes.byref(val))
    return bool(val.value) if hr >= 0 else default


def _read_double_prop(elem_ptr: ctypes.c_void_p, slot: int) -> Optional[float]:
    val = ctypes.c_double(0.0)
    vt = _vtable(elem_ptr)
    hr = _PROTO_GET_DOUBLE(vt[slot])(elem_ptr, ctypes.byref(val))
    return float(val.value) if hr >= 0 else None


def _read_rect_prop(elem_ptr: ctypes.c_void_p, slot: int) -> Optional[Tuple[int, int, int, int]]:
    rect = wintypes.RECT()
    vt = _vtable(elem_ptr)
    hr = _PROTO_GET_RECT(vt[slot])(elem_ptr, ctypes.byref(rect))
    if hr < 0:
        return None
    return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)


def _clean_label(raw: str, max_len: int = 120) -> str:
    if not raw:
        return ""
    collapsed = " ".join(raw.split())
    return collapsed[:max_len]


def _get_primary_screen_size(screen_size: Optional[Tuple[int, int]] = None) -> Tuple[int, int]:
    if screen_size is not None:
        w, h = int(screen_size[0]), int(screen_size[1])
        return max(1, w), max(1, h)
    if os.name == "nt" and _user32 is not None:
        try:
            w = int(_user32.GetSystemMetrics(SM_CXSCREEN))
            h = int(_user32.GetSystemMetrics(SM_CYSCREEN))
            if w > 0 and h > 0:
                return w, h
        except Exception:
            pass
    return 1920, 1080


def _intersect_rects(
    a: Optional[Tuple[int, int, int, int]],
    b: Optional[Tuple[int, int, int, int]],
) -> Optional[Tuple[int, int, int, int]]:
    """Intersect pixel bounds. Keep an empty clip distinct from an unbounded clip."""
    if a is None:
        return b
    if b is None:
        return a
    l, t, r, btm = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    if r - l < 2 or btm - t < 2:
        return (0, 0, 0, 0)
    return l, t, r, btm


def _rect_to_norm_box(
    rect: Tuple[int, int, int, int],
    screen_w: int,
    screen_h: int,
    clip: Optional[Tuple[int, int, int, int]] = None,
) -> Optional[Tuple[int, int, int, int]]:
    """Convert pixel (left, top, right, bottom) to normalized (cx, cy, width, height) in 0..1000.

    When `clip` (the owning window / web viewport rect) is given, only the visible part of the
    element is used, so a link half-scrolled under a browser toolbar is targeted on its visible
    portion (or dropped when almost nothing of it is visible).
    """
    left, top, right, bottom = rect
    if right <= left or bottom <= top:
        return None
    # Clip to primary display bounds to verify on-screen intersection
    ix1 = max(0, left)
    iy1 = max(0, top)
    ix2 = min(screen_w, right)
    iy2 = min(screen_h, bottom)
    min_side = 2
    if clip is not None:
        ix1, iy1 = max(ix1, clip[0]), max(iy1, clip[1])
        ix2, iy2 = min(ix2, clip[2]), min(iy2, clip[3])
        min_side = 4
    if ix2 - ix1 < min_side or iy2 - iy1 < min_side:
        return None
    cx_px = (ix1 + ix2) * 0.5
    cy_px = (iy1 + iy2) * 0.5
    denom_x = max(1, screen_w - 1)
    denom_y = max(1, screen_h - 1)
    nx = int(round(max(0.0, min(1000.0, (cx_px / denom_x) * 1000.0))))
    ny = int(round(max(0.0, min(1000.0, (cy_px / denom_y) * 1000.0))))
    nw = max(1, int(round(((ix2 - ix1) / max(1, screen_w)) * 1000.0)))
    nh = max(1, int(round(((iy2 - iy1) / max(1, screen_h)) * 1000.0)))
    return nx, ny, nw, nh


# ---------------------------------------------------------------------------
# Query scoring & matching (pure Python — fast & deterministic)
# ---------------------------------------------------------------------------

def _matches_control_type(elem_type: str, requested_type: str) -> bool:
    req = requested_type.strip().lower()
    if not req:
        return True
    et = elem_type.strip().lower()
    if et == req:
        return True
    allowed = CONTROL_TYPE_FILTER_ALIASES.get(req)
    if allowed is not None:
        return et in allowed
    return req in et


def _text_match_score(name_l: str, needle_l: str) -> float:
    """Compute raw text similarity score in [0..100] between element label and query."""
    if not name_l or not needle_l:
        return 0.0
    if name_l == needle_l:
        return 100.0
    if name_l.startswith(needle_l):
        # Tighter prefix matches win over long verbose labels
        length_ratio = len(needle_l) / max(len(name_l), 1)
        return 84.0 + 10.0 * length_ratio
    if re.search(rf"\b{re.escape(needle_l)}\b", name_l):
        length_ratio = len(needle_l) / max(len(name_l), 1)
        return 72.0 + 10.0 * length_ratio
    if needle_l in name_l:
        length_ratio = len(needle_l) / max(len(name_l), 1)
        return 60.0 + 8.0 * length_ratio
    if len(name_l) >= 3 and name_l in needle_l:
        length_ratio = len(name_l) / max(len(needle_l), 1)
        return 48.0 + 8.0 * length_ratio

    q_tokens = _TOKEN_RE.findall(needle_l)
    n_tokens = _TOKEN_RE.findall(name_l)
    if not q_tokens or not n_tokens:
        return 0.0
    q_set = set(q_tokens)
    n_set = set(n_tokens)
    overlap = q_set & n_set
    if not overlap:
        # Check prefix overlap for tokens >= 3 chars (e.g. "subs" -> "subscribe")
        prefix_hits = 0
        for qt in q_set:
            if len(qt) >= 3 and any(nt.startswith(qt) for nt in n_set):
                prefix_hits += 1
        if prefix_hits == 0:
            return 0.0
        recall = prefix_hits / len(q_set)
        return 30.0 * recall

    recall = len(overlap) / len(q_set)
    precision = len(overlap) / len(n_set)
    return 44.0 * recall + 12.0 * precision


def score_element_match(
    element: Dict[str, Any],
    query: str,
    control_type: str = "",
) -> float:
    """Score how well a UI element matches a query and optional control_type filter."""
    elem_type = str(element.get("control_type", "") or "")
    if control_type and not _matches_control_type(elem_type, control_type):
        return 0.0

    q_clean = " ".join(str(query or "").strip().lower().split())
    if not q_clean:
        return CONTROL_TYPE_PRIORITY.get(elem_type, 0.0) + 1.0

    name_l = " ".join(str(element.get("name", "") or "").strip().lower().split())
    if not name_l:
        return 0.0

    best_text = _text_match_score(name_l, q_clean)
    if best_text < 95 and matches_label(q_clean, name_l):
        best_text = 95.0

    # Check semantic aliases if direct match is not already exact
    if best_text < 95.0:
        aliases = QUERY_ALIASES.get(q_clean, ())
        if not aliases:
            # Also check single-token alias lookup (e.g. "search youtube" -> "search")
            first_tok = q_clean.split(" ", 1)[0]
            if first_tok in QUERY_ALIASES and len(q_clean.split()) <= 3:
                aliases = QUERY_ALIASES[first_tok]
        for alias in aliases:
            alias_score = _text_match_score(name_l, alias) * 0.88
            if alias_score > best_text:
                best_text = alias_score

    if best_text <= 0.0:
        return 0.0

    type_bonus = CONTROL_TYPE_PRIORITY.get(elem_type, 0.0)
    # Extra priority for text inputs when query asks for a search/address/input field
    q_words = set(_TOKEN_RE.findall(q_clean))
    if (q_words & _INPUT_HINT_WORDS) and elem_type in {"Edit", "ComboBox", "Document"}:
        type_bonus += 6.0

    return round(best_text + type_bonus, 3)


def _normalize_element_state(elem: Dict[str, Any]) -> str:
    raw = str(elem.get("state") or elem.get("toggle_state") or "").strip().lower()
    if raw in {"on", "off", "indeterminate", "selected", "unselected"}:
        return raw
    if "selected" in elem and isinstance(elem["selected"], bool):
        return "selected" if elem["selected"] else "unselected"
    return ""


def _compact_element(elem: Dict[str, Any]) -> Dict[str, Any]:
    state = _normalize_element_state(elem)
    out = {
        "name": str(elem.get("name", "")),
        "control_type": str(elem.get("control_type", "")),
        "x": int(elem.get("x", 0)),
        "y": int(elem.get("y", 0)),
        "width": int(elem.get("width", 0)),
        "height": int(elem.get("height", 0)),
        **{k: elem[k] for k in ("dialog", "enabled", "automation_id", "runtime_id", "value", "min", "max") if k in elem},
    }
    if state:
        out["state"] = state
    return out


# ---------------------------------------------------------------------------
# Pure ctypes COM UIA traversal session
# ---------------------------------------------------------------------------

class _COMInitGuard:
    """Safely initializes COM MTA on the calling thread without failing on STA threads."""

    def __init__(self) -> None:
        self._should_uninit = False

    def __enter__(self) -> "_COMInitGuard":
        if os.name != "nt" or _ole32 is None:
            return self
        hr = int(_ole32.CoInitializeEx(None, COINIT_MULTITHREADED)) & 0xFFFFFFFF
        if hr in (S_OK, S_FALSE):
            self._should_uninit = True
        elif hr == RPC_E_CHANGED_MODE:
            # Thread already initialized COM in STA mode — safe to proceed, do NOT uninit.
            self._should_uninit = False
        return self

    def __exit__(self, _exc_type, _exc, _tb) -> None:
        if self._should_uninit and _ole32 is not None:
            try:
                _ole32.CoUninitialize()
            except Exception:
                pass


def _create_uia_and_cache() -> Tuple[Optional[ctypes.c_void_p], Optional[ctypes.c_void_p]]:
    if os.name != "nt" or _ole32 is None:
        return None, None
    p_uia = ctypes.c_void_p()
    hr = _ole32.CoCreateInstance(
        ctypes.byref(CLSID_CUIAutomation),
        None,
        CLSCTX_INPROC_SERVER,
        ctypes.byref(IID_IUIAutomation),
        ctypes.byref(p_uia),
    )
    if hr < 0 or not p_uia.value:
        return None, None

    p_cache = ctypes.c_void_p()
    try:
        vt_uia = _vtable(p_uia)
        # IUIAutomation::CreateCacheRequest is vtable slot 20
        hr = _PROTO_OUT_PTR(vt_uia[20])(p_uia, ctypes.byref(p_cache))
        if hr >= 0 and p_cache.value:
            vt_cache = _vtable(p_cache)
            add_prop = _PROTO_ADD_PROPERTY(vt_cache[3])
            for prop_id in (
                UIA_ControlTypePropertyId,
                UIA_NamePropertyId,
                UIA_BoundingRectanglePropertyId,
                UIA_IsOffscreenPropertyId,
                UIA_IsEnabledPropertyId,
                UIA_IsKeyboardFocusablePropertyId,
                UIA_AutomationIdPropertyId,
                UIA_HelpTextPropertyId,
                UIA_IsPasswordPropertyId,
                30070,  # UIA_ExpandCollapseExpandCollapseStatePropertyId
                30079,  # UIA_SelectionItemIsSelectedPropertyId
                30086,  # UIA_ToggleToggleStatePropertyId
                30157,  # UIA_LandmarkTypePropertyId
                30173,  # UIA_HeadingLevelPropertyId
                30174,  # UIA_IsDialogPropertyId
            ):
                add_prop(p_cache, prop_id)
        else:
            p_cache = None
    except Exception:
        _com_release(p_cache)
        p_cache = None

    return p_uia, p_cache


def _extract_element_fields(
    elem_ptr: ctypes.c_void_p,
    cached: bool,
) -> Tuple[str, str, str, Optional[Tuple[int, int, int, int]], bool, bool, bool]:
    """Read (name, control_type, automation_id, rect, is_offscreen, is_enabled, is_focusable)."""
    if cached:
        # IUIAutomationElement Cached* vtable slots
        ct_id = _read_int_prop(elem_ptr, 53, 0)
        name = _clean_label(_read_bstr_prop(elem_ptr, 55))
        focusable = _read_bool_prop(elem_ptr, 59, False)
        enabled = _read_bool_prop(elem_ptr, 60, True)
        auto_id = _clean_label(_read_bstr_prop(elem_ptr, 61), max_len=80)
        offscreen = _read_bool_prop(elem_ptr, 70, False)
        rect = _read_rect_prop(elem_ptr, 75)
    else:
        # IUIAutomationElement Current* vtable slots
        ct_id = _read_int_prop(elem_ptr, 21, 0)
        name = _clean_label(_read_bstr_prop(elem_ptr, 23))
        focusable = _read_bool_prop(elem_ptr, 27, False)
        enabled = _read_bool_prop(elem_ptr, 28, True)
        auto_id = _clean_label(_read_bstr_prop(elem_ptr, 29), max_len=80)
        offscreen = _read_bool_prop(elem_ptr, 38, False)
        rect = _read_rect_prop(elem_ptr, 43)
    ct_name = CONTROL_TYPE_NAMES.get(ct_id, f"Control({ct_id})" if ct_id else "Unknown")
    return name, ct_name, auto_id, rect, offscreen, enabled, focusable


def _is_dialog(ptr, cached):
    # GetCachedPropertyValue / GetCurrentPropertyValue. VARIANT is at most
    # 24 bytes on Windows. Unsupported properties can return an interface.
    value = (ctypes.c_uint64 * 3)()
    try:
        hr = _PROTO_PROPERTY(_vtable(ptr)[12 if cached else 10])(ptr, 30174, ctypes.byref(value))
        return hr >= 0 and value[0] & 0xffff == 11 and bool(value[1] & 0xffff)
    finally:
        _oleaut32.VariantClear(ctypes.byref(value))


def _runtime_id(elem_ptr):
    """UIA GetRuntimeId returns a caller-owned SAFEARRAY of 32-bit integers."""
    array = ctypes.c_void_p()
    try:
        if _PROTO_OUT_PTR(_vtable(elem_ptr)[4])(elem_ptr, ctypes.byref(array)) < 0 or not array.value:
            return ()
        lo, hi = ctypes.c_long(), ctypes.c_long()
        if (_oleaut32.SafeArrayGetLBound(array, 1, ctypes.byref(lo)) < 0
                or _oleaut32.SafeArrayGetUBound(array, 1, ctypes.byref(hi)) < 0
                or not 0 <= hi.value - lo.value < 64):
            return ()
        values = []
        for i in range(lo.value, hi.value + 1):
            index, value = ctypes.c_long(i), ctypes.c_int32()
            if _oleaut32.SafeArrayGetElement(array, ctypes.byref(index), ctypes.byref(value)) < 0:
                return ()
            values.append(value.value)
        return tuple(values)
    finally:
        if array.value:
            _oleaut32.SafeArrayDestroy(array)


def _writable_value(elem_ptr: ctypes.c_void_p) -> bool:
    """Require UIA ValuePattern and an explicit writable result. Never read the value."""
    iid = _make_guid("a94cd8b1-0844-4cd6-9d2d-640537ab39e9")
    pattern = ctypes.c_void_p()
    try:
        # IUIAutomationElement.GetCurrentPatternAs / IUIAutomationValuePattern.CurrentIsReadOnly
        hr = _PROTO_PATTERN_AS(_vtable(elem_ptr)[14])(elem_ptr, 10002, ctypes.byref(iid), ctypes.byref(pattern))
        return bool(hr >= 0 and pattern.value and not _read_bool_prop(pattern, 5, True))
    finally:
        _com_release(pattern)


UIA_RANGE_VALUE_PATTERN_ID = 10003
IID_IUIAutomationRangeValuePattern_STR = "59213f4f-7346-49e5-b120-80555987a648"


def _read_range_value(elem_ptr: ctypes.c_void_p) -> Optional[Dict[str, Any]]:
    """Read current, min, max, and readonly state via UIA RangeValuePattern."""
    iid = _make_guid(IID_IUIAutomationRangeValuePattern_STR)
    pattern = ctypes.c_void_p()
    try:
        hr = _PROTO_PATTERN_AS(_vtable(elem_ptr)[14])(
            elem_ptr, UIA_RANGE_VALUE_PATTERN_ID, ctypes.byref(iid), ctypes.byref(pattern)
        )
        if hr < 0 or not pattern.value:
            return None
        val = _read_double_prop(pattern, 4)
        readonly = _read_bool_prop(pattern, 5, False)
        maximum = _read_double_prop(pattern, 6)
        minimum = _read_double_prop(pattern, 7)
        if val is None:
            return None
        return {"value": val, "min": minimum, "max": maximum, "readonly": readonly}
    except Exception:
        return None
    finally:
        _com_release(pattern)


def _extract_setting_state(elem_ptr: ctypes.c_void_p, ct_name: str, cached: bool) -> str:
    """Read non-sensitive toggle/selection state via cached/current UIA VARIANT properties."""
    if ct_name not in {"CheckBox", "RadioButton", "Button", "SplitButton", "ComboBox", "ListItem", "TabItem", "MenuItem"}:
        return ""
    slot = 12 if cached else 10
    value = (ctypes.c_uint64 * 3)()
    try:
        hr = _PROTO_PROPERTY(_vtable(elem_ptr)[slot])(elem_ptr, 30086, ctypes.byref(value))
        vt = value[0] & 0xFFFF
        if hr >= 0 and vt == 3:
            t_val = ctypes.c_int32(value[1] & 0xFFFFFFFF).value
            if t_val in (0, 1, 2):
                return ("off", "on", "indeterminate")[t_val]
    except Exception:
        pass
    finally:
        _oleaut32.VariantClear(ctypes.byref(value))

    value2 = (ctypes.c_uint64 * 3)()
    try:
        hr = _PROTO_PROPERTY(_vtable(elem_ptr)[slot])(elem_ptr, 30079, ctypes.byref(value2))
        vt = value2[0] & 0xFFFF
        if hr >= 0 and vt == 11:
            is_sel = bool(value2[1] & 0xFFFF)
            if is_sel:
                return "selected"
            if ct_name == "RadioButton":
                return "unselected"
    except Exception:
        pass
    finally:
        _oleaut32.VariantClear(ctypes.byref(value2))
    return ""


def _extract_expanded_state(elem_ptr: ctypes.c_void_p, ct_name: str, cached: bool) -> Optional[bool]:
    """Read UIA ExpandCollapseState (30070): 0=Collapsed -> False, 1/2=Expanded -> True."""
    if ct_name not in {"Button", "SplitButton", "ComboBox", "MenuItem", "TreeItem"}:
        return None
    slot = 12 if cached else 10
    value = (ctypes.c_uint64 * 3)()
    try:
        hr = _PROTO_PROPERTY(_vtable(elem_ptr)[slot])(elem_ptr, 30070, ctypes.byref(value))
        vt = value[0] & 0xFFFF
        if hr >= 0 and vt == 3:
            e_val = ctypes.c_int32(value[1] & 0xFFFFFFFF).value
            if e_val == 0:
                return False
            if e_val in (1, 2):
                return True
    except Exception:
        pass
    finally:
        _oleaut32.VariantClear(ctypes.byref(value))
    return None


_LANDMARK_NAMES: Dict[int, str] = {
    80001: "form",
    80002: "main",
    80003: "navigation",
    80004: "search",
}


def _extract_landmark(elem_ptr: ctypes.c_void_p, cached: bool) -> str:
    """Read UIA LandmarkType (30157) -> canonical landmark string, or ''."""
    slot = 12 if cached else 10
    value = (ctypes.c_uint64 * 3)()
    try:
        hr = _PROTO_PROPERTY(_vtable(elem_ptr)[slot])(elem_ptr, 30157, ctypes.byref(value))
        vt = value[0] & 0xFFFF
        if hr >= 0 and vt == 3:
            lm_id = ctypes.c_int32(value[1] & 0xFFFFFFFF).value
            return _LANDMARK_NAMES.get(lm_id, "")
    except Exception:
        pass
    finally:
        _oleaut32.VariantClear(ctypes.byref(value))
    return ""


def _extract_heading_level(elem_ptr: ctypes.c_void_p, cached: bool) -> int:
    """Read UIA HeadingLevel (30173): 80051..80059 -> 1..9, else 0."""
    slot = 12 if cached else 10
    value = (ctypes.c_uint64 * 3)()
    try:
        hr = _PROTO_PROPERTY(_vtable(elem_ptr)[slot])(elem_ptr, 30173, ctypes.byref(value))
        vt = value[0] & 0xFFFF
        if hr >= 0 and vt == 3:
            hl_id = ctypes.c_int32(value[1] & 0xFFFFFFFF).value
            if 80051 <= hl_id <= 80059:
                return hl_id - 80050
    except Exception:
        pass
    finally:
        _oleaut32.VariantClear(ctypes.byref(value))
    return 0


def _extract_extra_fields(elem_ptr: ctypes.c_void_p, cached: bool) -> Tuple[str, bool]:
    """Read (help_text, is_password). Help text often carries tooltips/ARIA descriptions of icon-only buttons."""
    if cached:
        # IUIAutomationElement::get_CachedHelpText = 63, get_CachedIsPassword = 67
        help_text = _clean_label(_read_bstr_prop(elem_ptr, 63))
        is_password = _read_bool_prop(elem_ptr, 67, False)
    else:
        # IUIAutomationElement::get_CurrentHelpText = 31, get_CurrentIsPassword = 35
        help_text = _clean_label(_read_bstr_prop(elem_ptr, 31))
        is_password = _read_bool_prop(elem_ptr, 35, False)
    return help_text, is_password


def _full_element(elem: Dict[str, Any]) -> Dict[str, Any]:
    """Compact element plus optional rich metadata used by screen grounding."""
    out = _compact_element(elem)
    out["help"] = str(elem.get("help", "") or "")
    out["is_password"] = bool(elem.get("is_password", False))
    return out


# ---------------------------------------------------------------------------
# Public UIAutomationInspector class & convenience helpers
# ---------------------------------------------------------------------------

class UIAutomationInspector:
    """Fast, time-bounded Windows UI Automation inspector for the foreground window."""

    RESOLVE_MIN_SCORE = 30.0

    def __init__(
        self,
        screen_size: Optional[Tuple[int, int]] = None,
        max_nodes: int = 1600,
        max_depth: int = 32,
        element_provider: Optional[Callable[[float], List[Dict[str, Any]]]] = None,
        focused_provider: Optional[Callable[[float], Optional[Dict[str, Any]]]] = None,
        point_provider: Optional[Callable[[float, float], List[Dict[str, Any]]]] = None,
        slider_provider: Optional[Callable[[Dict[str, Any], float], Dict[str, Any]]] = None,
    ):
        self._screen_size = screen_size
        self.max_nodes = max(20, int(max_nodes))
        self.max_depth = max(1, int(max_depth))
        self._element_provider = element_provider
        self._focused_provider = focused_provider
        self._point_provider = point_provider
        self._slider_provider = slider_provider
        self.scan_truncated = False
        self.dialog_visible = False

    def elements_at_point(self, nx: float, ny: float, max_ancestors: int = 12) -> List[Dict[str, Any]]:
        """Hit-test the topmost UI element at normalized (nx, ny) and return it plus its ancestors.

        Each entry: {name, help, automation_id, control_type}. Returns [] when unavailable (never raises).
        Used to confirm, right before clicking, that the intended element is really under the pointer.
        """
        if self._point_provider is not None:
            try:
                return [dict(e) for e in (self._point_provider(nx, ny) or []) if isinstance(e, dict)]
            except Exception:
                return []
        if os.name != "nt" or _ole32 is None:
            return []
        screen_w, screen_h = _get_primary_screen_size(self._screen_size)
        px = int(round(max(0.0, min(1000.0, float(nx))) / 1000.0 * (screen_w - 1)))
        py = int(round(max(0.0, min(1000.0, float(ny))) / 1000.0 * (screen_h - 1)))
        chain: List[Dict[str, Any]] = []
        try:
            with _COMInitGuard():
                p_uia, p_cache = _create_uia_and_cache()
                _com_release(p_cache)
                if not p_uia:
                    return []
                p_walker = ctypes.c_void_p()
                p_elem = ctypes.c_void_p()
                try:
                    vt_uia = _vtable(p_uia)
                    # IUIAutomation::ElementFromPoint is slot 7
                    hr = _PROTO_ELEM_FROM_POINT(vt_uia[7])(p_uia, wintypes.POINT(px, py), ctypes.byref(p_elem))
                    if hr < 0 or not p_elem.value:
                        return []
                    hr = _PROTO_OUT_PTR(vt_uia[14])(p_uia, ctypes.byref(p_walker))
                    get_parent = _PROTO_WALK_ELEM(_vtable(p_walker)[3]) if hr >= 0 and p_walker.value else None
                    for _ in range(max(1, int(max_ancestors))):
                        name, ct_name, auto_id, _rect, _off, _en, _foc = _extract_element_fields(p_elem, cached=False)
                        help_text, _pw = _extract_extra_fields(p_elem, cached=False)
                        if ct_name in {"Window", "Pane", "Group", "Custom"} and _is_dialog(p_elem, False):
                            for descendant in chain:
                                descendant["dialog"] = name or auto_id or "(dialog)"
                            break
                        if ct_name == "Window":
                            break
                        chain_item: Dict[str, Any] = {
                            "name": name,
                            "help": help_text,
                            "automation_id": auto_id,
                            "enabled": _en and not _off,
                            "control_type": ct_name,
                        }
                        st = _extract_setting_state(p_elem, ct_name, cached=False)
                        if st:
                            chain_item["state"] = st
                        if ct_name == "CheckBox":
                            chain_item["runtime_id"] = _runtime_id(p_elem)
                        chain.append(chain_item)
                        if get_parent is None:
                            break
                        parent = ctypes.c_void_p()
                        hr_p = get_parent(p_walker, p_elem, ctypes.byref(parent))
                        _com_release(p_elem)
                        p_elem = parent
                        if hr_p < 0 or not p_elem.value:
                            break
                finally:
                    _com_release(p_elem)
                    _com_release(p_walker)
                    _com_release(p_uia)
        except Exception:
            return chain
        return chain

    def scan_elements(self, timeout_s: float = 0.9) -> List[Dict[str, Any]]:
        """Return every visible interactive element of the foreground window with rich metadata.

        Each dict has name, control_type, x, y, width, height (normalized 0..1000), help and is_password.
        Never raises; returns [] when UI Automation is unavailable.
        """
        try:
            return self._scan_raw(timeout_s=timeout_s)
        except Exception:
            return []

    def _scan_foreground_elements(self, timeout_s: float) -> List[Dict[str, Any]]:
        visible = self._scan_raw(timeout_s=timeout_s)
        in_dialog = self.dialog_visible or any(e.get("dialog") for e in visible)
        return [_compact_element(e) for e in visible if e.get("enabled", True)
                and (not in_dialog or e.get("dialog"))]

    @staticmethod
    def _find_main_sibling_hwnd(fg_hwnd: int, screen_w: int, screen_h: int) -> int:
        """When a small floating popup (e.g. Chrome Google One-Tap) is foreground, return the main window of the same PID."""
        if os.name != "nt" or _user32 is None or not fg_hwnd:
            return 0
        try:
            fg_rect = wintypes.RECT()
            if not _user32.GetWindowRect(fg_hwnd, ctypes.byref(fg_rect)):
                return 0
            fg_area = max(0, fg_rect.right - fg_rect.left) * max(0, fg_rect.bottom - fg_rect.top)
            screen_area = max(1, screen_w * screen_h)
            if fg_area >= screen_area * 0.40:
                return 0  # Foreground is already a full/large window.

            fg_pid = wintypes.DWORD(0)
            _user32.GetWindowThreadProcessId(fg_hwnd, ctypes.byref(fg_pid))
            if not fg_pid.value:
                return 0

            best_hwnd = 0
            best_area = fg_area

            @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
            def _enum_cb(cand, _lparam):
                nonlocal best_hwnd, best_area
                if int(cand) == int(fg_hwnd):
                    return True
                if not _user32.IsWindowVisible(cand) or _user32.IsIconic(cand):
                    return True
                cpid = wintypes.DWORD(0)
                _user32.GetWindowThreadProcessId(cand, ctypes.byref(cpid))
                if int(cpid.value) != int(fg_pid.value):
                    return True
                r = wintypes.RECT()
                if _user32.GetWindowRect(cand, ctypes.byref(r)):
                    area = max(0, r.right - r.left) * max(0, r.bottom - r.top)
                    if area > best_area:
                        best_area = area
                        best_hwnd = int(cand)
                return True

            _user32.EnumWindows(_enum_cb, 0)
            return best_hwnd
        except Exception:
            return 0

    def _scan_raw(self, timeout_s: float) -> List[Dict[str, Any]]:
        self.scan_truncated = False
        self.dialog_visible = False
        if self._element_provider is not None:
            try:
                raw = self._element_provider(timeout_s)
                elements = [_full_element(e) for e in raw if isinstance(e, dict)]
                self.dialog_visible = any(e.get("dialog") for e in elements)
                return elements
            except Exception:
                return []

        if os.name != "nt" or _ole32 is None or _user32 is None:
            return []

        screen_w, screen_h = _get_primary_screen_size(self._screen_size)
        hwnd = int(_user32.GetForegroundWindow() or 0)
        if not hwnd:
            return []

        results = self._scan_hwnd(hwnd, timeout_s=timeout_s, screen_w=screen_w, screen_h=screen_h)
        # If foreground is a tiny floating popup (e.g. Google One-Tap "Continue as ..."), also scan
        # the owning app's main window so buttons behind the popup (e.g. "Log in") remain clickable.
        if len(results) <= 8 and not self.dialog_visible:
            sibling = self._find_main_sibling_hwnd(hwnd, screen_w, screen_h)
            if sibling:
                sib_results = self._scan_hwnd(sibling, timeout_s=max(0.45, timeout_s * 0.8), screen_w=screen_w, screen_h=screen_h)
                results.extend(sib_results)
        return results

    def _scan_hwnd(self, hwnd: int, *, timeout_s: float, screen_w: int, screen_h: int) -> List[Dict[str, Any]]:
        deadline = time.monotonic() + max(0.05, float(timeout_s))
        results: List[Dict[str, Any]] = []
        seen_keys = []

        # Visible bounds of the window itself; web/Electron Documents narrow this further to their viewport.
        window_clip: Optional[Tuple[int, int, int, int]] = None
        try:
            wr = wintypes.RECT()
            if _user32 is not None and _user32.GetWindowRect(hwnd, ctypes.byref(wr)) and wr.right > wr.left and wr.bottom > wr.top:
                window_clip = (int(wr.left), int(wr.top), int(wr.right), int(wr.bottom))
        except Exception:
            window_clip = None

        try:
            with _COMInitGuard():
                p_uia, p_cache = _create_uia_and_cache()
                if not p_uia:
                    return []

                p_walker = ctypes.c_void_p()
                p_root = ctypes.c_void_p()
                ClipRect = Optional[Tuple[int, int, int, int]]
                Node = Tuple[ctypes.c_void_p, int, bool, ClipRect, str, str, str, bool]
                queue: deque[Node] = deque()
                content_queue: deque[Node] = deque()
                try:
                    vt_uia = _vtable(p_uia)
                    # IUIAutomation::ControlViewWalker is slot 14
                    hr = _PROTO_OUT_PTR(vt_uia[14])(p_uia, ctypes.byref(p_walker))
                    if hr < 0 or not p_walker.value:
                        return []

                    use_cache = bool(p_cache and p_cache.value)
                    if use_cache:
                        # IUIAutomation::ElementFromHandleBuildCache is slot 10
                        hr = _PROTO_ELEM_FROM_HWND_CACHE(vt_uia[10])(p_uia, hwnd, p_cache, ctypes.byref(p_root))
                        if hr < 0 or not p_root.value:
                            use_cache = False
                            p_root = ctypes.c_void_p()
                            hr = _PROTO_ELEM_FROM_HWND(vt_uia[6])(p_uia, hwnd, ctypes.byref(p_root))
                    else:
                        # IUIAutomation::ElementFromHandle is slot 6
                        hr = _PROTO_ELEM_FROM_HWND(vt_uia[6])(p_uia, hwnd, ctypes.byref(p_root))

                    if hr < 0 or not p_root.value:
                        return []

                    vt_walker = _vtable(p_walker)
                    if use_cache:
                        get_first_child = _PROTO_WALK_ELEM_CACHE(vt_walker[10])
                        get_next_sibling = _PROTO_WALK_ELEM_CACHE(vt_walker[12])
                    else:
                        get_first_child = _PROTO_WALK_ELEM(vt_walker[4])
                        get_next_sibling = _PROTO_WALK_ELEM(vt_walker[6])

                    # Two-lane BFS: nodes inside a web/Electron "Document" (page content such as
                    # Instagram/YouTube/WhatsApp buttons) get most of the time budget so they are
                    # not starved by browser chrome (tabs, bookmarks), while app chrome still gets
                    # a guaranteed share.
                    queue.append((p_root, 0, False, window_clip, "", "", "", False))
                    p_root = ctypes.c_void_p()  # ownership transferred to queue
                    visited = 0
                    turn = 0
                    has_document = False
                    doc_seq = 0
                    uid_seq = 0
                    landmark_to_region = {
                        "navigation": "nav",
                        "main": "main",
                        "form": "form",
                        "search": "header",
                        "complementary": "aside",
                        "banner": "header",
                        "contentinfo": "footer",
                    }

                    while (queue or content_queue) and visited < self.max_nodes:
                        if time.monotonic() >= deadline:
                            break

                        turn += 1
                        if content_queue and (not queue or turn % 4 != 0):
                            elem_ptr, depth, in_doc, clip, dialog, doc_id, landmark_anc, collapsed_anc = content_queue.popleft()
                        else:
                            elem_ptr, depth, in_doc, clip, dialog, doc_id, landmark_anc, collapsed_anc = queue.popleft()
                        visited += 1
                        try:
                            descend = True
                            child_in_doc = in_doc
                            child_clip = clip
                            child_doc_id = doc_id
                            child_landmark = landmark_anc
                            child_collapsed = collapsed_anc
                            is_top_doc = False
                            heading_level = 0
                            if depth > 0:
                                name, ct_name, auto_id, rect, offscreen, enabled, focusable = _extract_element_fields(
                                    elem_ptr, cached=use_cache
                                )
                                node_landmark = _extract_landmark(elem_ptr, cached=use_cache)
                                if node_landmark:
                                    child_landmark = node_landmark
                                if ct_name == "Text":
                                    heading_level = _extract_heading_level(elem_ptr, cached=use_cache)
                                if (not offscreen and ct_name in {"Window", "Pane", "Group", "Custom"}
                                        and _is_dialog(elem_ptr, use_cache)):
                                    self.dialog_visible = True
                                    dialog = name or auto_id or "(dialog)"
                                    child_clip = _intersect_rects(clip, rect)
                                if ct_name == "Document":
                                    if not in_doc:
                                        doc_seq += 1
                                        child_doc_id = f"d{doc_seq}"
                                        is_top_doc = True
                                    child_in_doc = True
                                    has_document = True
                                    # Page content is only visible inside the document viewport.
                                    child_clip = _intersect_rects(clip, rect)
                                # Offscreen subtrees (scrolled-away lists, hidden panels) are skipped
                                # entirely so the node budget is spent on what the user can see.
                                if offscreen:
                                    descend = False
                                node_expanded = _extract_expanded_state(elem_ptr, ct_name, cached=use_cache)
                                if node_expanded is False and ct_name not in {"Button", "SplitButton"}:
                                    child_collapsed = True
                                is_candidate = (
                                    ct_name in INTERACTIVE_CONTROL_TYPES
                                    or (ct_name in FOCUSABLE_EXTRA_TYPES and focusable)
                                    or (heading_level >= 1)
                                )
                                if is_candidate and not offscreen and not collapsed_anc and rect is not None:
                                    box = _rect_to_norm_box(rect, screen_w, screen_h, clip=clip)
                                    if box is not None:
                                        nx, ny, nw, nh = box
                                        clipped_px = _intersect_rects(clip, rect) if clip is not None else rect
                                        help_text, is_password = _extract_extra_fields(elem_ptr, cached=use_cache)
                                        label = name
                                        if not label and help_text:
                                            label = help_text
                                        if not label and auto_id:
                                            label = auto_id
                                        if not label and ct_name in {"Edit", "ComboBox", "Document"} and nw >= 15 and nh >= 10:
                                            label = ct_name
                                        if label:
                                            # Deduplicate near-identical overlapping controls
                                            lbl_l = (label.casefold(), dialog, auto_id, enabled)
                                            dup = False
                                            for sk_lbl, sk_ct, sk_x, sk_y in seen_keys:
                                                if sk_lbl == lbl_l and sk_ct == ct_name and abs(sk_x - nx) <= 4 and abs(sk_y - ny) <= 4:
                                                    dup = True
                                                    break
                                            if not dup:
                                                seen_keys.append((lbl_l, ct_name, nx, ny))
                                                uid_seq += 1
                                                st = "" if is_password else _extract_setting_state(elem_ptr, ct_name, cached=use_cache)
                                                exp = None if is_password else node_expanded
                                                region = ""
                                                if dialog:
                                                    region = "modal"
                                                elif child_landmark in landmark_to_region:
                                                    region = landmark_to_region[child_landmark]
                                                elif in_doc:
                                                    region = "nav" if ct_name in {"MenuItem", "TreeItem", "TabItem"} else "page"
                                                elif has_document or ct_name == "TabItem":
                                                    region = "browser_chrome"
                                                entry_dict: Dict[str, Any] = {
                                                    "name": label,
                                                    "control_type": ct_name,
                                                    "x": nx,
                                                    "y": ny,
                                                    "width": nw,
                                                    "height": nh,
                                                    "help": help_text if help_text != label else "",
                                                    "is_password": bool(is_password),
                                                    "enabled": enabled,
                                                    "offscreen": False,
                                                    "collapsed_ancestor": bool(collapsed_anc),
                                                    "automation_id": auto_id,
                                                    "dialog": dialog,
                                                    "uid": f"u{uid_seq}",
                                                    "chrome": not in_doc and not is_top_doc and (has_document or ct_name == "TabItem"),
                                                    "interactive": ct_name not in {"Text", "Image", "StatusBar", "Separator", "ToolTip", "Header", "TitleBar", "ProgressBar", "ScrollBar"},
                                                }
                                                if clipped_px is not None:
                                                    entry_dict["rect_px"] = tuple(int(v) for v in clipped_px)
                                                if child_doc_id:
                                                    entry_dict["doc"] = child_doc_id
                                                if is_top_doc:
                                                    entry_dict["top_document"] = True
                                                if child_landmark:
                                                    entry_dict["landmark"] = child_landmark
                                                if heading_level >= 1:
                                                    entry_dict["heading_level"] = heading_level
                                                if region:
                                                    entry_dict["region"] = region
                                                if exp is not None:
                                                    entry_dict["expanded"] = exp
                                                if st:
                                                    entry_dict["state"] = st
                                                if ct_name in {"Edit", "ComboBox", "Document", "CheckBox", "Slider"}:
                                                    entry_dict["runtime_id"] = _runtime_id(elem_ptr)
                                                if ct_name == "Slider":
                                                    rv = _read_range_value(elem_ptr)
                                                    if rv is not None:
                                                        entry_dict["value"] = rv["value"]
                                                        if rv["min"] is not None:
                                                            entry_dict["min"] = rv["min"]
                                                        if rv["max"] is not None:
                                                            entry_dict["max"] = rv["max"]
                                                results.append(entry_dict)

                            pending = len(queue) + len(content_queue)
                            if depth >= self.max_depth or visited + pending >= self.max_nodes:
                                self.scan_truncated = True
                            # Enqueue children for BFS if within depth & budget
                            if descend and depth < self.max_depth and (visited + pending) < self.max_nodes and time.monotonic() < deadline:
                                target_q = content_queue if child_in_doc else queue
                                child = ctypes.c_void_p()
                                if use_cache:
                                    hr_c = get_first_child(p_walker, elem_ptr, p_cache, ctypes.byref(child))
                                else:
                                    hr_c = get_first_child(p_walker, elem_ptr, ctypes.byref(child))

                                while hr_c >= 0 and child.value:
                                    if time.monotonic() >= deadline or (visited + len(queue) + len(content_queue)) >= self.max_nodes:
                                        _com_release(child)
                                        break
                                    target_q.append((child, depth + 1, child_in_doc, child_clip, dialog, child_doc_id, child_landmark, child_collapsed))
                                    next_sib = ctypes.c_void_p()
                                    if use_cache:
                                        hr_c = get_next_sibling(p_walker, child, p_cache, ctypes.byref(next_sib))
                                    else:
                                        hr_c = get_next_sibling(p_walker, child, ctypes.byref(next_sib))
                                    child = next_sib
                        finally:
                            _com_release(elem_ptr)
                finally:
                    if queue or content_queue or time.monotonic() >= deadline:
                        self.scan_truncated = True
                    for pending_q in (queue, content_queue):
                        while pending_q:
                            _com_release(pending_q.popleft()[0])
                    _com_release(p_root)
                    _com_release(p_walker)
                    _com_release(p_cache)
                    _com_release(p_uia)
        except Exception:
            return results

        return results

    def find_ui_elements(
        self,
        query: str = "",
        control_type: str = "",
        limit: int = 25,
        timeout_s: float = TARGET_SCAN_SECONDS,
    ) -> List[Dict[str, Any]]:
        """Inspect active foreground window and return matching visible interactive elements."""
        cap = max(1, min(100, int(limit)))
        q = str(query or "").strip()
        ct = str(control_type or "").strip()

        try:
            elements = self._scan_foreground_elements(timeout_s=timeout_s)
        except Exception:
            return []

        if not elements:
            return []

        if q:
            scored: List[Tuple[float, int, Dict[str, Any]]] = []
            for elem in elements:
                sc = score_element_match(elem, q, control_type=ct)
                if sc > 0.0:
                    scored.append((sc, -len(str(elem.get("name", ""))), elem))
            scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
            return [_compact_element(item[2]) for item in scored[:cap]]

        filtered = [e for e in elements if (not ct or _matches_control_type(str(e.get("control_type", "")), ct))]
        filtered.sort(
            key=lambda e: (
                -CONTROL_TYPE_PRIORITY.get(str(e.get("control_type", "")), 0.0),
                int(e.get("y", 0)) // 35,
                int(e.get("x", 0)),
            )
        )
        return [_compact_element(e) for e in filtered[:cap]]

    def resolve_element(
        self,
        query: str,
        control_type: str = "",
        timeout_s: float = TARGET_SCAN_SECONDS,
    ) -> Optional[Dict[str, Any]]:
        """Return the single best-matching visible interactive element, or None."""
        q = str(query or "").strip()
        if not q:
            return None
        ct = str(control_type or "").strip()

        try:
            elements = self._scan_foreground_elements(timeout_s=timeout_s)
        except Exception:
            return None

        label = " ".join(q.casefold().split())
        exact = [e for e in elements if (not ct or _matches_control_type(e["control_type"], ct))
                 and " ".join(e["name"].casefold().split()) == label]
        if exact:
            return _compact_element(exact[0]) if len(exact) == 1 else None

        ranked: List[Tuple[float, Dict[str, Any]]] = []
        for elem in elements:
            sc = score_element_match(elem, q, control_type=ct)
            if sc < self.RESOLVE_MIN_SCORE:
                continue
            ranked.append((sc, elem))
        ranked.sort(key=lambda item: item[0], reverse=True)
        if not ranked:
            return None
        # Similar matches at different positions are not a reliable target.
        # Let the caller inspect the candidates rather than guessing.
        best_score, best = ranked[0]
        for score, candidate in ranked[1:]:
            if best_score - score >= 5.0:
                break
            if (candidate.get("x"), candidate.get("y")) != (best.get("x"), best.get("y")):
                return None
        return _compact_element(best)

    def get_focused_element(self, timeout_s: float = 0.15) -> Optional[Dict[str, Any]]:
        """Return the currently keyboard-focused UI element as {name, control_type, x, y}, or None."""
        if self._focused_provider is not None:
            try:
                res = self._focused_provider(timeout_s)
                if not isinstance(res, dict):
                    return None
                return {
                    "name": str(res.get("name", "")),
                    "control_type": str(res.get("control_type", "")),
                    "x": int(res.get("x", 0)),
                    "y": int(res.get("y", 0)),
                    **{k: res[k] for k in ("is_password", "editable", "automation_id", "runtime_id") if k in res},
                }
            except Exception:
                return None

        if os.name != "nt" or _ole32 is None:
            return None

        deadline = time.monotonic() + max(0.03, float(timeout_s))
        screen_w, screen_h = _get_primary_screen_size(self._screen_size)

        try:
            with _COMInitGuard():
                p_uia, p_cache = _create_uia_and_cache()
                if not p_uia:
                    return None
                p_elem = ctypes.c_void_p()
                try:
                    if time.monotonic() >= deadline:
                        return None
                    vt_uia = _vtable(p_uia)
                    use_cache = bool(p_cache and p_cache.value)
                    if use_cache:
                        # IUIAutomation::GetFocusedElementBuildCache is slot 12
                        hr = _PROTO_FOCUSED_CACHE(vt_uia[12])(p_uia, p_cache, ctypes.byref(p_elem))
                        if hr < 0 or not p_elem.value:
                            use_cache = False
                            p_elem = ctypes.c_void_p()
                            hr = _PROTO_OUT_PTR(vt_uia[8])(p_uia, ctypes.byref(p_elem))
                    else:
                        # IUIAutomation::GetFocusedElement is slot 8
                        hr = _PROTO_OUT_PTR(vt_uia[8])(p_uia, ctypes.byref(p_elem))
                    if hr < 0 or not p_elem.value:
                        return None

                    name, ct_name, auto_id, rect, _offscreen, enabled, _focusable = _extract_element_fields(
                        p_elem, cached=use_cache
                    )
                    label = name or auto_id
                    box = _rect_to_norm_box(rect, screen_w, screen_h) if rect is not None else None
                    if not box or _offscreen or not enabled:
                        return None
                    nx, ny = (box[0], box[1]) if box is not None else (0, 0)
                    return {
                        "name": label,
                        "control_type": ct_name,
                        "runtime_id": _runtime_id(p_elem),
                        "automation_id": auto_id,
                        "is_password": _read_bool_prop(p_elem, 67 if use_cache else 35, True),
                        "editable": ct_name in {"Edit", "ComboBox", "Document"} and _writable_value(p_elem),
                        "x": nx,
                        "y": ny,
                    }
                finally:
                    _com_release(p_elem)
                    _com_release(p_cache)
                    _com_release(p_uia)
        except Exception:
            return None

    def set_slider_value(
        self,
        target: Dict[str, Any],
        value: float,
        timeout_s: float = TARGET_SCAN_SECONDS,
    ) -> Dict[str, Any]:
        """Set a UIA Slider via RangeValuePattern.SetValue and read CurrentValue back."""
        req = float(value)
        if self._slider_provider is not None:
            return dict(self._slider_provider(dict(target), req))
        if os.name != "nt" or _ole32 is None or _user32 is None:
            return {"supported": False, "actual": None, "error": "Windows UI Automation is unavailable."}

        hwnd = int(_user32.GetForegroundWindow() or 0)
        if not hwnd:
            return {"supported": False, "actual": None, "error": "No foreground window."}

        want_name = " ".join(str(target.get("name", "") or "").strip().casefold().split())
        want_auto = str(target.get("automation_id", "") or "").strip()
        want_rt = tuple(target.get("runtime_id") or ())
        deadline = time.monotonic() + max(0.1, float(timeout_s))

        try:
            with _COMInitGuard():
                p_uia, p_cache = _create_uia_and_cache()
                _com_release(p_cache)
                if not p_uia:
                    return {"supported": False, "actual": None, "error": "UI Automation unavailable."}
                p_walker = ctypes.c_void_p()
                p_root = ctypes.c_void_p()
                queue: deque[ctypes.c_void_p] = deque()
                try:
                    vt_uia = _vtable(p_uia)
                    hr = _PROTO_OUT_PTR(vt_uia[14])(p_uia, ctypes.byref(p_walker))
                    if hr < 0 or not p_walker.value:
                        return {"supported": False, "actual": None, "error": "UI Automation walker unavailable."}
                    hr = _PROTO_ELEM_FROM_HWND(vt_uia[6])(p_uia, hwnd, ctypes.byref(p_root))
                    if hr < 0 or not p_root.value:
                        return {"supported": False, "actual": None, "error": "Cannot inspect foreground window."}
                    vt_walker = _vtable(p_walker)
                    get_first_child = _PROTO_WALK_ELEM(vt_walker[4])
                    get_next_sibling = _PROTO_WALK_ELEM(vt_walker[6])
                    queue.append(p_root)
                    p_root = ctypes.c_void_p()
                    visited = 0
                    while queue and visited < self.max_nodes and time.monotonic() < deadline:
                        elem_ptr = queue.popleft()
                        visited += 1
                        try:
                            name, ct_name, auto_id, _rect, offscreen, enabled, _foc = _extract_element_fields(
                                elem_ptr, cached=False
                            )
                            if ct_name == "Slider" and enabled and not offscreen:
                                matched = False
                                if want_rt and _runtime_id(elem_ptr) == want_rt:
                                    matched = True
                                elif want_auto and auto_id == want_auto:
                                    matched = not want_name or " ".join(name.casefold().split()) == want_name
                                elif want_name:
                                    help_text, _pw = _extract_extra_fields(elem_ptr, cached=False)
                                    lbl = " ".join((name or help_text or auto_id).casefold().split())
                                    matched = lbl == want_name
                                if matched:
                                    iid = _make_guid(IID_IUIAutomationRangeValuePattern_STR)
                                    pattern = ctypes.c_void_p()
                                    try:
                                        hr_p = _PROTO_PATTERN_AS(_vtable(elem_ptr)[14])(
                                            elem_ptr, UIA_RANGE_VALUE_PATTERN_ID,
                                            ctypes.byref(iid), ctypes.byref(pattern),
                                        )
                                        if hr_p < 0 or not pattern.value:
                                            return {
                                                "supported": False,
                                                "actual": None,
                                                "error": "Slider does not support RangeValuePattern.",
                                            }
                                        readonly = _read_bool_prop(pattern, 5, False)
                                        prev_v = _read_double_prop(pattern, 4)
                                        max_v = _read_double_prop(pattern, 6)
                                        min_v = _read_double_prop(pattern, 7)
                                        if readonly:
                                            return {
                                                "supported": False,
                                                "minimum": min_v,
                                                "maximum": max_v,
                                                "previous": prev_v,
                                                "actual": prev_v,
                                                "error": "Slider is read-only.",
                                            }
                                        if (min_v is not None and req < min_v) or (max_v is not None and req > max_v):
                                            min_s = f"{min_v:g}" if min_v is not None else "-inf"
                                            max_s = f"{max_v:g}" if max_v is not None else "inf"
                                            return {
                                                "supported": True,
                                                "out_of_range": True,
                                                "minimum": min_v,
                                                "maximum": max_v,
                                                "previous": prev_v,
                                                "actual": prev_v,
                                                "error": f"Requested value {req:g} is outside [{min_s}, {max_s}].",
                                            }
                                        hr_set = _PROTO_SET_DOUBLE(_vtable(pattern)[3])(pattern, ctypes.c_double(req))
                                        if hr_set < 0:
                                            actual_v = _read_double_prop(pattern, 4)
                                            return {
                                                "supported": True,
                                                "minimum": min_v,
                                                "maximum": max_v,
                                                "previous": prev_v,
                                                "actual": actual_v,
                                                "error": "RangeValuePattern.SetValue failed.",
                                            }
                                        time.sleep(0.06)
                                        actual_v = _read_double_prop(pattern, 4)
                                        return {
                                            "supported": True,
                                            "minimum": min_v,
                                            "maximum": max_v,
                                            "previous": prev_v,
                                            "actual": actual_v,
                                        }
                                    finally:
                                        _com_release(pattern)
                            if not offscreen:
                                child = ctypes.c_void_p()
                                hr_c = get_first_child(p_walker, elem_ptr, ctypes.byref(child))
                                while hr_c >= 0 and child.value:
                                    if time.monotonic() >= deadline or (visited + len(queue)) >= self.max_nodes:
                                        _com_release(child)
                                        break
                                    queue.append(child)
                                    next_sib = ctypes.c_void_p()
                                    hr_c = get_next_sibling(p_walker, child, ctypes.byref(next_sib))
                                    child = next_sib
                        finally:
                            _com_release(elem_ptr)
                finally:
                    while queue:
                        _com_release(queue.popleft())
                    _com_release(p_root)
                    _com_release(p_walker)
                    _com_release(p_uia)
        except Exception as exc:
            return {"supported": False, "actual": None, "error": str(exc)}
        return {"supported": False, "actual": None, "error": "Matching Slider control was not found in foreground window."}


# Module-level convenience helpers
_DEFAULT_INSPECTOR = UIAutomationInspector()


def find_ui_elements(
    query: str = "",
    control_type: str = "",
    limit: int = 25,
    timeout_s: float = TARGET_SCAN_SECONDS,
) -> List[Dict[str, Any]]:
    return _DEFAULT_INSPECTOR.find_ui_elements(query=query, control_type=control_type, limit=limit, timeout_s=timeout_s)


def resolve_element(
    query: str,
    control_type: str = "",
    timeout_s: float = TARGET_SCAN_SECONDS,
) -> Optional[Dict[str, Any]]:
    return _DEFAULT_INSPECTOR.resolve_element(query=query, control_type=control_type, timeout_s=timeout_s)


def get_focused_element(timeout_s: float = 0.15) -> Optional[Dict[str, Any]]:
    return _DEFAULT_INSPECTOR.get_focused_element(timeout_s=timeout_s)
