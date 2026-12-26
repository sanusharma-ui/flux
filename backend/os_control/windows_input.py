"""Native Windows OS controller using Win32 SendInput, DPI-aware coordinates, and window APIs."""

import ctypes
from ctypes import wintypes
import math
import os
from pathlib import Path
import re
import subprocess
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse
import webbrowser

from backend.os_control.safety import SafetyGuard, SafetyViolation
from backend.os_control.screen import norm_to_pixel, pixel_to_norm
from backend.telemetry import trace


# Ensure process is Per-Monitor DPI aware so screen capture and cursor pixels align 1:1.
def _enable_dpi_awareness() -> None:
    if os.name != "nt":
        return
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


_enable_dpi_awareness()

# Win32 SendInput constants and structures
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_ABSOLUTE = 0x8000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

SM_CXSCREEN = 0
SM_CYSCREEN = 1

SW_SHOW = 5
SW_RESTORE = 9
GA_ROOTOWNER = 3
ASFW_ANY = 0xFFFFFFFF
DWMWA_CLOAKED = 14

ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("_u",)
    _fields_ = [("type", wintypes.DWORD), ("_u", _INPUT_UNION)]


# Virtual-Key map for common keys and modifiers
VK_MAP: Dict[str, int] = {
    "backspace": 0x08,
    "bs": 0x08,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "shift": 0x10,
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "menu": 0x12,
    "pause": 0x13,
    "capslock": 0x14,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "pageup": 0x21,
    "pgup": 0x21,
    "pagedown": 0x22,
    "pgdn": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "printscreen": 0x2C,
    "insert": 0x2D,
    "delete": 0x2E,
    "del": 0x2E,
    "win": 0x5B,
    "windows": 0x5B,
    "super": 0x5B,
    "meta": 0x5B,
    "f1": 0x70,
    "f2": 0x71,
    "f3": 0x72,
    "f4": 0x73,
    "f5": 0x74,
    "f6": 0x75,
    "f7": 0x76,
    "f8": 0x77,
    "f9": 0x78,
    "f10": 0x79,
    "f11": 0x7A,
    "f12": 0x7B,
    "volumeup": 0xAF,
    "volumedown": 0xAE,
    "volumemute": 0xAD,
    "playpause": 0xB3,
    "nexttrack": 0xB0,
    "prevtrack": 0xB1,
    "/": 0xBF,
    "slash": 0xBF,
    ".": 0xBE,
    "period": 0xBE,
    ",": 0xBC,
    "comma": 0xBC,
    "-": 0xBD,
    "minus": 0xBD,
    "=": 0xBB,
    "equal": 0xBB,
    ";": 0xBA,
    "semicolon": 0xBA,
    "[": 0xDB,
    "]": 0xDD,
    "\\": 0xDC,
    "'": 0xDE,
    "`": 0xC0,
}

EXTENDED_VKS = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B}

# Direct executable / URI shortcuts for common Windows applications
APP_ALIASES: Dict[str, Tuple[str, ...]] = {
    "notepad": ("notepad.exe",),
    "calculator": ("calc.exe",),
    "calc": ("calc.exe",),
    "explorer": ("explorer.exe",),
    "file explorer": ("explorer.exe",),
    "files": ("explorer.exe",),
    "chrome": ("chrome.exe",),
    "google chrome": ("chrome.exe",),
    "edge": ("msedge.exe",),
    "microsoft edge": ("msedge.exe",),
    "paint": ("mspaint.exe",),
    "task manager": ("taskmgr.exe",),
    "settings": ("ms-settings:",),
    "windows settings": ("ms-settings:",),
    "personalization": ("ms-settings:personalization",),
    "color settings": ("ms-settings:colors",),
    "display settings": ("ms-settings:display",),
    "bluetooth settings": ("ms-settings:bluetooth",),
    "sound settings": ("ms-settings:sound",),
    "whatsapp": ("whatsapp:",),
    "spotify": ("spotify:",),
    "terminal": ("wt.exe", "powershell.exe"),
    "powershell": ("powershell.exe",),
    "cmd": ("cmd.exe",),
    "command prompt": ("cmd.exe",),
    "vscode": ("code.cmd", "Code.exe"),
    "vs code": ("code.cmd", "Code.exe"),
    "visual studio code": ("code.cmd", "Code.exe"),
}

WINDOW_BROWSER_ALIASES: Dict[str, Tuple[str, ...]] = {
    "chromium": ("google chrome", "chromium", "microsoft edge", "brave"),
    "chrome": ("google chrome", "chrome", "chromium"),
    "google chrome": ("google chrome", "chrome", "chromium"),
    "edge": ("microsoft edge", "edge", "msedge"),
    "msedge": ("microsoft edge", "edge", "msedge"),
    "microsoft edge": ("microsoft edge", "edge", "msedge"),
    "firefox": ("mozilla firefox", "firefox"),
    "mozilla": ("mozilla firefox", "firefox"),
    "mozilla firefox": ("mozilla firefox", "firefox"),
    "brave": ("brave", "brave browser"),
    "opera": ("opera",),
    "vivaldi": ("vivaldi",),
    "arc": ("arc",),
    "browser": ("google chrome", "microsoft edge", "mozilla firefox", "brave", "opera", "vivaldi", "chromium"),
}


def resolve_vk(key_name: str) -> int:
    key = key_name.strip().lower()
    if key in VK_MAP:
        return VK_MAP[key]
    if len(key) == 1 and ("a" <= key <= "z" or "0" <= key <= "9"):
        return ord(key.upper())
    raise SafetyViolation(f"Unknown key name: {key_name!r}")


class WindowsController:
    """Controls mouse, keyboard, apps, and windows natively on Windows."""

    HOVER_DWELL_S = 0.04
    BUTTON_HOLD_S = 0.035

    def __init__(self, safety: Optional[SafetyGuard] = None):
        self.user32 = ctypes.windll.user32 if os.name == "nt" else None
        self.safety = safety or SafetyGuard(cursor_provider=self.get_cursor_pos)
        if self.safety._cursor_provider is None:
            self.safety._cursor_provider = self.get_cursor_pos

    def get_screen_size(self) -> Tuple[int, int]:
        if not self.user32:
            return 1920, 1080
        w = int(self.user32.GetSystemMetrics(SM_CXSCREEN))
        h = int(self.user32.GetSystemMetrics(SM_CYSCREEN))
        return max(1, w), max(1, h)

    def get_cursor_pos(self) -> Tuple[int, int]:
        if not self.user32:
            return 0, 0
        pt = wintypes.POINT()
        self.user32.GetCursorPos(ctypes.byref(pt))
        return int(pt.x), int(pt.y)

    def _window_at_pixel(self, px: int, py: int) -> Dict[str, object]:
        if os.name != "nt":
            raise RuntimeError("Window hit testing requires Windows.")
        api = ctypes.WinDLL("user32")
        api.WindowFromPoint.argtypes = [wintypes.POINT]
        api.WindowFromPoint.restype = wintypes.HWND
        api.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        api.GetAncestor.restype = wintypes.HWND
        api.GetForegroundWindow.restype = wintypes.HWND
        api.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        api.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        api.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        api.GetWindowLongW.restype = ctypes.c_long
        api.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
        api.GetWindow.restype = wintypes.HWND
        api.IsWindowVisible.argtypes = [wintypes.HWND]
        api.IsWindowVisible.restype = wintypes.BOOL
        api.IsIconic.argtypes = [wintypes.HWND]
        api.IsIconic.restype = wintypes.BOOL
        api.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        api.GetWindowRect.restype = wintypes.BOOL

        GWL_EXSTYLE = -20
        WS_EX_TRANSPARENT = 0x00000020
        GW_HWNDNEXT = 2
        DWMWA_CLOAKED = 14

        dwmapi = None
        try:
            dwmapi = ctypes.WinDLL("dwmapi")
            dwmapi.DwmGetWindowAttribute.argtypes = [
                wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD
            ]
            dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long
        except Exception:
            dwmapi = None

        def _is_click_through(hwnd: int) -> bool:
            if not hwnd:
                return False
            exstyle = int(api.GetWindowLongW(hwnd, GWL_EXSTYLE))
            return bool(exstyle & WS_EX_TRANSPARENT)

        def _is_cloaked(hwnd: int) -> bool:
            if not hwnd or dwmapi is None:
                return False
            cloaked = wintypes.DWORD(0)
            hr = dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
            return hr == 0 and cloaked.value != 0

        child = api.WindowFromPoint(wintypes.POINT(px, py))
        root = api.GetAncestor(child, 2) if child else None

        # WindowFromPoint returns click-through WS_EX_TRANSPARENT overlays from other processes
        # (such as FLUX's fullscreen Screen Aura window) even though real SendInput clicks pass
        # straight through them. Walk Z-order downward to the first real clickable window at (px, py).
        if root and _is_click_through(int(root)):
            cand = api.GetWindow(root, GW_HWNDNEXT)
            resolved = None
            steps = 0
            while cand and steps < 200:
                steps += 1
                if api.IsWindowVisible(cand) and not api.IsIconic(cand) and not _is_click_through(int(cand)) and not _is_cloaked(int(cand)):
                    r = wintypes.RECT()
                    if api.GetWindowRect(cand, ctypes.byref(r)):
                        if r.left <= px < r.right and r.top <= py < r.bottom:
                            resolved = cand
                            break
                cand = api.GetWindow(cand, GW_HWNDNEXT)
            if resolved:
                root = resolved

        pid = wintypes.DWORD()
        title = ctypes.create_unicode_buffer(512)
        rect_norm: Optional[Tuple[int, int, int, int]] = None
        if root:
            api.GetWindowThreadProcessId(root, ctypes.byref(pid))
            api.GetWindowTextW(root, title, len(title))
            r = wintypes.RECT()
            if api.GetWindowRect(root, ctypes.byref(r)):
                sw, sh = self.get_screen_size()
                rect_norm = (
                    max(0, min(1000, int(round((r.left / max(1, sw - 1)) * 1000)))),
                    max(0, min(1000, int(round((r.top / max(1, sh - 1)) * 1000)))),
                    max(0, min(1000, int(round((r.right / max(1, sw - 1)) * 1000)))),
                    max(0, min(1000, int(round((r.bottom / max(1, sh - 1)) * 1000)))),
                )
        fg_hwnd = int(api.GetForegroundWindow() or 0)
        fg_pid = wintypes.DWORD(0)
        if fg_hwnd:
            api.GetWindowThreadProcessId(fg_hwnd, ctypes.byref(fg_pid))
        result: Dict[str, object] = {
            "hwnd": int(root or 0),
            "foreground": fg_hwnd,
            "pid": int(pid.value),
            "foreground_pid": int(fg_pid.value),
            "title": title.value,
        }
        if rect_norm is not None:
            result["rect_norm"] = rect_norm
        return result

    def _hud_handle(self) -> int:
        handle = os.environ.get("FLUX_HUD_HWND", "")
        pid = os.environ.get("FLUX_UI_PID", "")
        if not self.user32 or not handle.isdecimal() or not pid.isdecimal():
            return 0
        hwnd = int(handle)
        return hwnd if hwnd and self._window_pid(hwnd) == int(pid) else 0

    def clear_hud(self, nx: float, ny: float) -> bool:
        """Move only our own HUD, never click through or change the foreground."""
        hwnd = self._hud_handle()
        if not hwnd or not self.user32.IsWindowVisible(hwnd):
            return False
        x = self.safety.validate_norm_coord(nx, "x")
        y = self.safety.validate_norm_coord(ny, "y")
        px, py = norm_to_pixel(x, y, *self.get_screen_size())
        rect, work = wintypes.RECT(), wintypes.RECT()
        if not self.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return False
        if not (rect.left <= px < rect.right and rect.top <= py < rect.bottom):
            return False
        if not self.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(work), 0):  # SPI_GETWORKAREA
            return False
        width, height = rect.right - rect.left, rect.bottom - rect.top
        if width >= work.right - work.left or height >= work.bottom - work.top:
            return False
        left = work.left if px >= (work.left + work.right) / 2 else work.right - width
        top = work.top if py >= (work.top + work.bottom) / 2 else work.bottom - height
        self.safety.check()
        # SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE
        if not self.user32.SetWindowPos(hwnd, 0, left, top, 0, 0, 0x15):
            return False
        self.safety.sleep_interruptible(0.08)
        trace("OS", "hud_relocated", "Moved FLUX away from target",
              meta={"x": nx, "y": ny, "left": left, "top": top})
        return True

    def recover_scroll_focus(self, title: str) -> None:
        """Only reclaim focus from our HUD for a unique exact window title."""
        hwnd = self._hud_handle()
        if hwnd and title and self.user32.GetForegroundWindow() == hwnd:
            matches = [w for w in self.list_windows(limit=60)
                       if w["title"].casefold() == title.casefold() and not w["minimized"]]
            if len(matches) == 1 and self.user32.GetForegroundWindow() == hwnd:
                self._force_focus_hwnd(int(matches[0]["hwnd"]), title)

    def validate_pointer_target(self, nx: float, ny: float) -> None:
        nx = self.safety.validate_norm_coord(nx, "x")
        ny = self.safety.validate_norm_coord(ny, "y")
        px, py = norm_to_pixel(nx, ny, *self.get_screen_size())
        hit = self._window_at_pixel(px, py)
        ui_pid = os.environ.get("FLUX_UI_PID", "")
        reason = ""
        same_process = bool(hit.get("pid") and hit.get("foreground_pid") and hit["pid"] == hit["foreground_pid"])
        if ui_pid and str(hit["pid"]) == ui_pid:
            rect_norm = hit.get("rect_norm")
            box_hint = ""
            if isinstance(rect_norm, tuple) and len(rect_norm) == 4:
                box_hint = f" (covering x={rect_norm[0]}..{rect_norm[2]}, y={rect_norm[1]}..{rect_norm[3]})"
            reason = (
                f"Target is the FLUX interface{box_hint}. "
                "Focus the user's intended app and click an unobstructed area outside the HUD, or use a keyboard shortcut."
            )
        elif not hit["hwnd"] or (hit["hwnd"] != hit["foreground"] and not same_process):
            reason = "Target point is outside the foreground window or covered by another window. Focus the intended app and inspect again."
            if hit.get("title"):
                reason += (f" Window under pointer: {str(hit['title'])[:160]!r}. "
                           "Use focus_window only if this is the intended app, then find_ui_elements again.")
        trace("OS", "pointer_target", reason or "Target belongs to foreground window", level="warn" if reason else "info",
              meta={"x": nx, "y": ny, **hit, "accepted": not bool(reason)})
        if reason:
            raise SafetyViolation(reason)

    def _send_inputs(self, items: List[INPUT]) -> None:
        if not self.user32 or not items:
            return
        arr = (INPUT * len(items))(*items)
        sent = int(self.user32.SendInput(len(items), arr, ctypes.sizeof(INPUT)))
        if sent != len(items):
            raise RuntimeError(f"Windows accepted {sent}/{len(items)} input events; target may be unavailable or elevated.")

    def _abs_mouse_coords(self, px: int, py: int) -> Tuple[int, int]:
        w, h = self.get_screen_size()
        ax = int(round((max(0, min(w - 1, px)) * 65535) / max(1, w - 1)))
        ay = int(round((max(0, min(h - 1, py)) * 65535) / max(1, h - 1)))
        return ax, ay

    def _move_pixel(self, px: int, py: int) -> None:
        self.safety.check()
        ax, ay = self._abs_mouse_coords(px, py)
        inp = INPUT(
            type=INPUT_MOUSE,
            mi=MOUSEINPUT(dx=ax, dy=ay, mouseData=0, dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE, time=0, dwExtraInfo=0),
        )
        self._send_inputs([inp])
        actual_x, actual_y = self.get_cursor_pos()
        # SendInput is asynchronous and 0..65535 quantization can drift 1-2px on scaled displays;
        # snap synchronously via SetCursorPos when the OS cursor hasn't landed on the exact pixel.
        if self.user32 and (abs(actual_x - px) > 1 or abs(actual_y - py) > 1):
            try:
                self.user32.SetCursorPos(int(px), int(py))
                actual_x, actual_y = self.get_cursor_pos()
            except Exception:
                pass
        # Record the actual OS cursor position to avoid false mouse-takeover aborts.
        self.safety.record_agent_cursor(actual_x, actual_y)

    # Human-like pointer motion: glide along an eased path so apps receive a realistic stream of
    # WM_MOUSEMOVE events (hover menus, YouTube thumbnails, tooltips) instead of a teleport.
    GLIDE_MIN_DISTANCE_PX = 24
    GLIDE_STEP_DELAY_S = 0.006

    @staticmethod
    def _glide_path(x0: int, y0: int, x1: int, y1: int) -> List[Tuple[int, int]]:
        """Intermediate points (excluding the exact target) along an ease-in-out path."""
        dist = math.hypot(x1 - x0, y1 - y0)
        if dist < WindowsController.GLIDE_MIN_DISTANCE_PX:
            return []
        steps = int(max(4, min(28, math.sqrt(dist) * 0.65)))
        points: List[Tuple[int, int]] = []
        for i in range(1, steps):
            t = i / steps
            eased = 3 * t * t - 2 * t * t * t  # smoothstep: slow start, fast middle, gentle landing
            pt = (int(round(x0 + (x1 - x0) * eased)), int(round(y0 + (y1 - y0) * eased)))
            if not points or points[-1] != pt:
                points.append(pt)
        return points

    def _glide_pixel(self, px: int, py: int) -> None:
        if self.user32:
            try:
                x0, y0 = self.get_cursor_pos()
            except Exception:
                x0, y0 = px, py
            for ix, iy in self._glide_path(x0, y0, px, py):
                self._move_pixel(ix, iy)
                self.safety.sleep_interruptible(self.GLIDE_STEP_DELAY_S)
        self._move_pixel(px, py)

    def move(self, nx: float, ny: float) -> Tuple[int, int]:
        nx = self.safety.validate_norm_coord(nx, "x")
        ny = self.safety.validate_norm_coord(ny, "y")
        w, h = self.get_screen_size()
        px, py = norm_to_pixel(nx, ny, w, h)
        self._glide_pixel(px, py)
        return px, py

    def _verify_cursor_at(self, px: int, py: int) -> None:
        """Do not send pointer input if the cursor moved away from the intended pixel."""
        x, y = self.get_cursor_pos()
        if abs(x - px) > 1 or abs(y - py) > 1:
            raise SafetyViolation(
                f"Cursor moved away from the target (expected ({px}, {py}), got ({x}, {y})); inspect the screen and try again."
            )

    def click(
        self, nx: float, ny: float, button: str = "left", clicks: int = 1,
        *, before_press: Optional[Callable[..., None]] = None,
    ) -> Tuple[int, int]:
        btn = button.strip().lower()
        if btn not in {"left", "right", "middle"}:
            raise SafetyViolation(f"Unsupported mouse button: {button!r}")
        count = max(1, min(3, int(clicks)))
        self.validate_pointer_target(nx, ny)
        expected_window = self.get_active_window().get("hwnd")
        px, py = self.move(nx, ny)
        # Brief hover dwell so hover-activated UI (menus, video cards, tooltips) settles before pressing.
        self.safety.sleep_interruptible(self.HOVER_DWELL_S)

        down_flag, up_flag = {
            "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
            "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
            "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
        }[btn]

        for idx in range(count):
            self.safety.check()
            check_x, check_y = px, py
            if before_press:
                cx, cy = self.get_cursor_pos()
                drift = max(abs(cx - px), abs(cy - py))
                if drift > 4:
                    self._verify_cursor_at(px, py)
                if drift > 1:
                    before_press(pixel_to_norm(cx, cy, *self.get_screen_size()))
                    check_x, check_y = cx, cy
                else:
                    before_press()
            # A scan can take time. Check physical input again after it finishes.
            if self.get_active_window().get("hwnd") != expected_window:
                raise SafetyViolation("Foreground window changed during mouse movement. Inspect again.")
            if (check_x, check_y) == (px, py):
                self.validate_pointer_target(nx, ny)
            else:
                self.validate_pointer_target(*pixel_to_norm(check_x, check_y, *self.get_screen_size()))
            self._verify_cursor_at(check_x, check_y)
            self.safety.check()
            # Press and release as separate events with a short, human-like hold: some Electron/web
            # widgets ignore zero-duration clicks delivered in a single SendInput burst.
            self._send_inputs([
                INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=down_flag, time=0, dwExtraInfo=0)),
            ])
            try:
                self.safety.sleep_interruptible(self.BUTTON_HOLD_S)
            finally:
                # Never leave a mouse button stuck down, even if the user aborts mid-click.
                self._send_inputs([
                    INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=up_flag, time=0, dwExtraInfo=0)),
                ])
            if idx + 1 < count:
                self.safety.sleep_interruptible(0.045)
        return px, py

    def double_click(self, nx: float, ny: float) -> Tuple[int, int]:
        return self.click(nx, ny, button="left", clicks=2)

    def right_click(self, nx: float, ny: float) -> Tuple[int, int]:
        return self.click(nx, ny, button="right", clicks=1)

    def drag(self, nx1: float, ny1: float, nx2: float, ny2: float, steps: int = 8) -> Tuple[Tuple[int, int], Tuple[int, int]]:
        nx1 = self.safety.validate_norm_coord(nx1, "x1")
        ny1 = self.safety.validate_norm_coord(ny1, "y1")
        nx2 = self.safety.validate_norm_coord(nx2, "x2")
        ny2 = self.safety.validate_norm_coord(ny2, "y2")
        w, h = self.get_screen_size()
        x1, y1 = norm_to_pixel(nx1, ny1, w, h)
        x2, y2 = norm_to_pixel(nx2, ny2, w, h)

        self._move_pixel(x1, y1)
        self.safety.sleep_interruptible(0.02)
        self._send_inputs([
            INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=MOUSEEVENTF_LEFTDOWN, time=0, dwExtraInfo=0))
        ])
        try:
            n_steps = max(2, min(40, int(steps)))
            for i in range(1, n_steps + 1):
                self.safety.check()
                ix = int(round(x1 + (x2 - x1) * (i / n_steps)))
                iy = int(round(y1 + (y2 - y1) * (i / n_steps)))
                self._move_pixel(ix, iy)
                self.safety.sleep_interruptible(0.008)
        finally:
            self._send_inputs([
                INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=MOUSEEVENTF_LEFTUP, time=0, dwExtraInfo=0))
            ])
        return (x1, y1), (x2, y2)

    def scroll(
        self, amount: int, nx: Optional[float] = None, ny: Optional[float] = None,
        *, after_first: Optional[Callable[[], None]] = None,
    ) -> int:
        if nx is None or ny is None:
            raise SafetyViolation("Scroll requires x and y inside the intended scrollable content area.")
        if int(amount) == 0:
            raise SafetyViolation("Scroll amount must be nonzero.")
        self.validate_pointer_target(nx, ny)
        scroll_hwnd = self.get_active_window().get("hwnd")
        if nx is not None and ny is not None:
            px, py = self.move(nx, ny)
            self.safety.sleep_interruptible(0.08)
        self.validate_pointer_target(nx, ny)
        # Deliver full wheel notches separately for compatibility with applications
        # that do not support fractional wheel deltas.
        clamped = max(-25, min(25, int(amount)))
        delta = 120 if clamped > 0 else -120
        for index in range(abs(clamped)):
            self.safety.check()
            self._verify_cursor_at(px, py)
            if self.get_active_window().get("hwnd") != scroll_hwnd:
                raise SafetyViolation("Foreground changed during scroll; stopped wheel input.")
            self.validate_pointer_target(nx, ny)
            inp = INPUT(
                type=INPUT_MOUSE,
                mi=MOUSEINPUT(dx=0, dy=0, mouseData=ctypes.c_uint32(delta).value, dwFlags=MOUSEEVENTF_WHEEL, time=0, dwExtraInfo=0),
            )
            self._send_inputs([inp])
            if index == 0 and abs(clamped) > 1 and after_first:
                after_first()
            elif index + 1 < abs(clamped):
                self.safety.sleep_interruptible(0.025)
        return clamped

    def type_text(self, text: str, press_enter: bool = False, *,
                  before_input: Optional[Callable[[], None]] = None) -> int:
        """Type arbitrary Unicode text (English, Hindi, Hinglish, symbols) via KEYEVENTF_UNICODE."""
        if not isinstance(text, str):
            raise SafetyViolation("text must be a string.")
        if len(text) > 4000:
            raise SafetyViolation("text exceeds maximum length of 4000 characters.")
        self.safety.check()

        # Encode as UTF-16LE code units so surrogate pairs (emoji) and Devanagari work cleanly.
        encoded = text.encode("utf-16-le")
        code_units = [int.from_bytes(encoded[i:i + 2], "little") for i in range(0, len(encoded), 2)]

        # Send one character (keydown + keyup) per SendInput call with brief pacing.
        # Windows 11 Notepad (WinUI 3 RichEdit) and Electron/UWP inputs drop characters when
        # many KEYEVENTF_UNICODE events are blasted in a single 0ms SendInput burst.
        char_delay = 0.002 if len(code_units) > 120 else 0.004
        idx = 0
        while idx < len(code_units):
            self.safety.check()
            if before_input:
                before_input()
            unit = code_units[idx]
            if unit == 0x000A:  # newline -> Enter
                self.press_key("enter")
                self.safety.sleep_interruptible(0.015)
                idx += 1
                continue
            if unit == 0x000D:
                idx += 1
                continue

            # Keep UTF-16 surrogate pairs together in one SendInput call so emoji stay intact.
            if 0xD800 <= unit <= 0xDBFF and idx + 1 < len(code_units) and 0xDC00 <= code_units[idx + 1] <= 0xDFFF:
                low = code_units[idx + 1]
                pair_events = [
                    INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=0, wScan=unit, dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=0)),
                    INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=0, wScan=low, dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=0)),
                    INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=0, wScan=unit, dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)),
                    INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=0, wScan=low, dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)),
                ]
                self._send_inputs(pair_events)
                idx += 2
            else:
                char_events = [
                    INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=0, wScan=unit, dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=0)),
                    INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=0, wScan=unit, dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)),
                ]
                self._send_inputs(char_events)
                idx += 1

            if idx < len(code_units):
                self.safety.sleep_interruptible(char_delay)

        if press_enter:
            self.safety.sleep_interruptible(0.025)
            if before_input:
                before_input()
            self.press_key("enter")
        return len(text)

    def press_key(self, key: str) -> str:
        self.safety.check()
        vk = resolve_vk(key)
        ext = KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0
        self._send_inputs([
            INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=vk, wScan=0, dwFlags=ext, time=0, dwExtraInfo=0)),
            INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=vk, wScan=0, dwFlags=ext | KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)),
        ])
        return key.strip().lower()

    def hotkey(self, keys: List[str]) -> List[str]:
        normalized = self.safety.validate_hotkey(keys)
        self.safety.check()
        vks = [resolve_vk(k) for k in normalized]
        downs = [
            INPUT(
                type=INPUT_KEYBOARD,
                ki=KEYBDINPUT(wVk=vk, wScan=0, dwFlags=KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0, time=0, dwExtraInfo=0),
            )
            for vk in vks
        ]
        ups = [
            INPUT(
                type=INPUT_KEYBOARD,
                ki=KEYBDINPUT(
                    wVk=vk,
                    wScan=0,
                    dwFlags=(KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0) | KEYEVENTF_KEYUP,
                    time=0,
                    dwExtraInfo=0,
                ),
            )
            for vk in reversed(vks)
        ]
        self._send_inputs(downs)
        try:
            self.safety.sleep_interruptible(0.02)
        finally:
            self._send_inputs(ups)
        return normalized

    def _is_window_cloaked(self, hwnd: int) -> bool:
        """True for suspended/hidden UWP or other-desktop windows that Windows still marks IsWindowVisible."""
        if os.name != "nt" or not hwnd:
            return False
        try:
            dwmapi = ctypes.windll.dwmapi
            cloaked = wintypes.DWORD(0)
            hr = dwmapi.DwmGetWindowAttribute(
                wintypes.HWND(hwnd),
                wintypes.DWORD(DWMWA_CLOAKED),
                ctypes.byref(cloaked),
                ctypes.sizeof(cloaked),
            )
            return hr == 0 and cloaked.value != 0
        except Exception:
            return False

    def _window_pid(self, hwnd: int) -> int:
        if not self.user32 or not hwnd:
            return 0
        try:
            pid = wintypes.DWORD(0)
            self.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            return int(pid.value)
        except Exception:
            return 0

    def get_active_window(self) -> Dict[str, object]:
        if not self.user32:
            return {"title": "", "hwnd": 0}
        hwnd = int(self.user32.GetForegroundWindow() or 0)
        if not hwnd:
            return {"title": "", "hwnd": 0}
        length = self.user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        self.user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if hwnd == self._hud_handle():
            title = "FLUX HUD"
        elif not title:
            ui_pid = os.environ.get("FLUX_UI_PID", "")
            if ui_pid and str(self._window_pid(hwnd)) == ui_pid:
                title = "FLUX HUD"
        rect = wintypes.RECT()
        bounds = None
        if self.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            bounds = (rect.left, rect.top, rect.right, rect.bottom)
        return {"title": title, "hwnd": hwnd, "bounds": bounds, "display": self.get_screen_size()}

    def window_layout(self, hwnd: int) -> Dict[str, object]:
        if not hwnd or not self.user32:
            return {}
        rect = wintypes.RECT()
        if not self.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return {}
        minimized = bool(self.user32.IsIconic(hwnd))
        maximized = bool(self.user32.IsZoomed(hwnd))
        width, height = rect.right - rect.left, rect.bottom - rect.top
        sw, sh = self.get_screen_size()
        style = self.user32.GetWindowLongW(hwnd, -16)
        # Only resizable, unowned main windows with a maximize button.
        eligible = bool(style & 0x40000 and style & 0x10000 and not self.user32.GetWindow(hwnd, 4))
        return {"state": "minimized" if minimized else "maximized" if maximized else "restored",
                "width": width, "height": height, "can_maximize": eligible,
                "compact": not minimized and not maximized and (width < sw * .42 or height < sh * .55)}

    def maximize_window(self, title: str, *, compact_only: bool = False) -> bool:
        active = self.get_active_window()
        hwnd = int(active.get("hwnd") or 0)
        if not title or title.casefold() != str(active.get("title", "")).casefold() or not hwnd:
            raise SafetyViolation("Focus the exact target window before maximizing.")
        layout = self.window_layout(hwnd)
        if layout.get("state") == "maximized" or (compact_only and not layout.get("compact")):
            return False
        if (not layout.get("can_maximize") or self._window_pid(hwnd) == os.getpid()
                or str(self._window_pid(hwnd)) == os.environ.get("FLUX_UI_PID")
                or self.user32.GetForegroundWindow() != hwnd):
            raise SafetyViolation("Window changed or cannot safely be maximized.")
        self.safety.check()
        self.user32.ShowWindowAsync(hwnd, 3)  # SW_MAXIMIZE
        for _ in range(12):
            self.safety.sleep_interruptible(.05)
            if self.user32.GetForegroundWindow() != hwnd:
                break
            if self.user32.IsZoomed(hwnd):
                self.safety.sleep_interruptible(.18)
                return True
        raise SafetyViolation("Maximize not confirmed. Inspect the foreground again.")

    def list_windows(self, limit: int = 25) -> List[Dict[str, object]]:
        if not self.user32:
            return []
        windows: List[Dict[str, object]] = []
        ui_pid = os.environ.get("FLUX_UI_PID", "")

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _enum_proc(hwnd, _lparam):
            if not self.user32.IsWindowVisible(hwnd):
                return True
            hwnd_i = int(hwnd)
            if ui_pid and str(self._window_pid(hwnd_i)) == ui_pid:
                return True
            is_min = bool(self.user32.IsIconic(hwnd))
            # Skip hidden/suspended UWP ghost windows (e.g. cloaked Settings/Calculator frames),
            # while keeping genuine minimized user windows.
            if not is_min and self._is_window_cloaked(hwnd_i):
                return True
            length = self.user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            self.user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip()
            low = title.lower()
            if title and low not in {"program manager", "flux"} and not low.startswith("flux —") and not low.startswith("flux -"):
                windows.append({"title": title, "hwnd": hwnd_i, "minimized": is_min, **self.window_layout(hwnd_i)})
            return len(windows) < limit

        self.user32.EnumWindows(_enum_proc, 0)
        return windows

    def _is_hwnd_foreground(self, hwnd: int, expected_title: str = "") -> bool:
        """True if `hwnd` (or its owned UWP/child frame) is currently the Windows foreground window."""
        active = self.get_active_window()
        fg = int(active.get("hwnd") or 0)
        if not fg:
            return False
        if fg == hwnd:
            return True
        if self.user32:
            try:
                owner = int(self.user32.GetAncestor(fg, GA_ROOTOWNER) or 0)
                if owner == hwnd:
                    return True
            except Exception:
                pass
        if expected_title:
            fg_title = str(active.get("title") or "").strip().lower()
            if fg_title and fg_title == expected_title.strip().lower():
                return True
        return False

    def _poll_until_foreground(self, hwnd: int, expected_title: str, timeout_s: float) -> bool:
        import time as _time
        deadline = _time.monotonic() + max(0.03, float(timeout_s))
        while True:
            if self._is_hwnd_foreground(hwnd, expected_title):
                return True
            remaining = deadline - _time.monotonic()
            if remaining <= 0:
                return False
            self.safety.sleep_interruptible(min(0.035, remaining))

    def _force_focus_hwnd(self, hwnd: int, expected_title: str = "") -> bool:
        """Reliably restore (if minimized) and foreground a window, even when FLUX HUD owns focus."""
        if not self.user32:
            return True
        try:
            is_min = bool(self.user32.IsIconic(hwnd))
        except Exception:
            is_min = False

        # Only SW_RESTORE when minimized so already-maximized windows stay maximized.
        try:
            self.user32.ShowWindow(hwnd, SW_RESTORE if is_min else SW_SHOW)
        except Exception:
            pass
        if is_min:
            self.safety.sleep_interruptible(0.06)

        # 1. Standard foreground request
        try:
            self.user32.AllowSetForegroundWindow(ASFW_ANY)
        except Exception:
            pass
        try:
            self.user32.BringWindowToTop(hwnd)
            self.user32.SetForegroundWindow(hwnd)
        except Exception:
            pass
        if self._poll_until_foreground(hwnd, expected_title, 0.14):
            return True

        # 2. Attach input queues between current thread, foreground window thread (e.g. FLUX HUD),
        #    and target window thread so Windows lifts the foreground lock cleanly.
        try:
            kernel32 = ctypes.windll.kernel32
            cur_tid = int(kernel32.GetCurrentThreadId())
            fg_hwnd = int(self.user32.GetForegroundWindow() or 0)
            fg_tid = int(self.user32.GetWindowThreadProcessId(fg_hwnd, None)) if fg_hwnd else 0
            tgt_tid = int(self.user32.GetWindowThreadProcessId(hwnd, None))
            attached_fg = bool(fg_tid and fg_tid != cur_tid and self.user32.AttachThreadInput(cur_tid, fg_tid, True))
            attached_tgt = bool(tgt_tid and tgt_tid != cur_tid and self.user32.AttachThreadInput(cur_tid, tgt_tid, True))
            try:
                self.user32.ShowWindow(hwnd, SW_RESTORE if bool(self.user32.IsIconic(hwnd)) else SW_SHOW)
                self.user32.BringWindowToTop(hwnd)
                self.user32.SetForegroundWindow(hwnd)
                try:
                    self.user32.SetActiveWindow(hwnd)
                except Exception:
                    pass
            finally:
                if attached_tgt:
                    self.user32.AttachThreadInput(cur_tid, tgt_tid, False)
                if attached_fg:
                    self.user32.AttachThreadInput(cur_tid, fg_tid, False)
        except Exception:
            pass
        if self._poll_until_foreground(hwnd, expected_title, 0.18):
            return True

        # 3. Native Windows Alt-Tab switcher API: reliably un-minimizes & activates UWP / Electron frames.
        try:
            self.user32.SwitchToThisWindow(hwnd, True)
        except Exception:
            pass
        return self._poll_until_foreground(hwnd, expected_title, 0.28)

    def focus_window(self, query: str) -> str:
        self.safety.check()
        needle = query.strip().lower()
        if not needle:
            raise SafetyViolation("Window title query cannot be empty.")
        windows = self.list_windows(limit=60)
        exact = [win for win in windows if str(win["title"]).lower() == needle]
        matches = exact
        if not matches and needle in WINDOW_BROWSER_ALIASES:
            for alias in WINDOW_BROWSER_ALIASES[needle]:
                pat = re.compile(rf"\b{re.escape(alias)}\b", re.IGNORECASE)
                alias_hits = [win for win in windows if pat.search(str(win["title"]))]
                if alias_hits:
                    matches = alias_hits
                    break
        if not matches:
            word_pat = re.compile(rf"\b{re.escape(needle)}\b", re.IGNORECASE)
            matches = [win for win in windows if word_pat.search(str(win["title"]))]
        if not matches:
            matches = [win for win in windows if needle in str(win["title"]).lower()]
        if len(matches) > 1:
            non_min = [w for w in matches if not w.get("minimized")]
            if len(non_min) == 1:
                matches = non_min
            else:
                choices = ", ".join(repr(str(w["title"])) for w in matches[:10])
                raise SafetyViolation(f"Multiple windows match {query!r}: {choices}. Choose an exact, unambiguous window title.")
        for win in matches:
            title = str(win["title"])
            hwnd = int(win["hwnd"])
            if self.user32 and not self._force_focus_hwnd(hwnd, expected_title=title):
                raise RuntimeError("Windows did not focus the requested window; no follow-up input should be sent.")
            return title
        open_titles = [str(w["title"]) for w in windows if w.get("title")]
        available = ", ".join(repr(t) for t in open_titles[:15]) if open_titles else "(none)"
        raise RuntimeError(f"No visible window matching {query!r} was found. Open windows: {available}")

    def _find_start_menu_shortcut(self, query: str) -> Optional[Path]:
        needle = query.strip().lower()
        roots = [
            Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
            Path(os.environ.get("PROGRAMDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        ]
        partial: Optional[Path] = None
        for root in roots:
            if not root.is_dir():
                continue
            for lnk in root.rglob("*.lnk"):
                stem = lnk.stem.lower()
                if stem == needle:
                    return lnk
                if needle in stem and partial is None:
                    partial = lnk
        return partial

    def _find_existing_app_window(self, app_name: str) -> Optional[Dict[str, object]]:
        """Find an already-open (including minimized) window matching `app_name`."""
        if not self.user32:
            return None
        needle = app_name.strip().lower()
        if not needle:
            return None
        windows = self.list_windows(limit=60)
        exact = [w for w in windows if str(w["title"]).lower() == needle]
        if len(exact) == 1:
            return exact[0]
        # Match whole word / app suffix (e.g. "notepad" in "Untitled - Notepad", "chrome" in "... - Google Chrome")
        pat = re.compile(rf"\b{re.escape(needle)}\b", re.IGNORECASE)
        matches = [w for w in windows if pat.search(str(w["title"]))]
        if len(matches) == 1:
            return matches[0]
        return None

    def _wait_for_launched_window(
        self,
        before_hwnds: set[int],
        before_fg: int,
        app_name: str = "",
        timeout_s: float = 2.5,
    ) -> None:
        """Wait briefly until a launched app window appears, and ensure it is restored & focused."""
        if not self.user32:
            return
        import time as _time
        deadline = _time.monotonic() + max(0.2, float(timeout_s))
        found_hwnd = 0
        found_title = ""
        while _time.monotonic() < deadline:
            self.safety.sleep_interruptible(0.12)
            active = self.get_active_window()
            cur_fg = int(active.get("hwnd") or 0)
            if cur_fg and cur_fg != before_fg:
                return
            wins = self.list_windows(limit=60)
            new_wins = [w for w in wins if int(w["hwnd"]) not in before_hwnds]
            if new_wins:
                found_hwnd = int(new_wins[0]["hwnd"])
                found_title = str(new_wins[0]["title"])
                break
            if app_name:
                existing = self._find_existing_app_window(app_name)
                if existing is not None:
                    found_hwnd = int(existing["hwnd"])
                    found_title = str(existing["title"])
                    break
        if found_hwnd:
            self._force_focus_hwnd(found_hwnd, expected_title=found_title)

    def open_app(self, name: str) -> str:
        self.safety.check()
        clean = name.strip()
        if not clean or len(clean) > 120:
            raise SafetyViolation("Application name must be between 1 and 120 characters.")
        if any(ch in clean for ch in (";", "&", "|", "`", "$", "\n", "\r")):
            raise SafetyViolation("Application name contains disallowed shell characters.")

        # If the app is already open (even minimized), restore and focus it instead of spawning a hidden duplicate.
        existing = self._find_existing_app_window(clean)
        if existing is not None:
            hwnd = int(existing["hwnd"])
            title = str(existing["title"])
            was_min = bool(existing.get("minimized"))
            if self._force_focus_hwnd(hwnd, expected_title=title):
                return f"{title} (restored from minimized)" if was_min else title

        before_hwnds = {int(w["hwnd"]) for w in self.list_windows(limit=60)} if self.user32 else set()
        before_fg = int(self.get_active_window().get("hwnd") or 0) if self.user32 else 0

        key = clean.lower()
        # 1. Try known aliases / URI protocols
        if key in APP_ALIASES:
            for target in APP_ALIASES[key]:
                try:
                    if target.endswith(":") or target.startswith("ms-settings:"):
                        os.startfile(target)
                        self._wait_for_launched_window(before_hwnds, before_fg, app_name=clean)
                        return clean
                    subprocess.Popen([target], close_fds=True)
                    self._wait_for_launched_window(before_hwnds, before_fg, app_name=clean)
                    return clean
                except OSError:
                    continue

        # 2. Try Start Menu shortcut match
        shortcut = self._find_start_menu_shortcut(clean)
        if shortcut is not None:
            os.startfile(str(shortcut))
            self._wait_for_launched_window(before_hwnds, before_fg, app_name=shortcut.stem)
            return shortcut.stem

        # 3. Try direct executable name (without shell=True)
        try:
            subprocess.Popen([clean], close_fds=True)
            self._wait_for_launched_window(before_hwnds, before_fg, app_name=clean)
            return clean
        except OSError as exc:
            raise RuntimeError(f"Could not launch app {clean!r}: {exc}") from exc

    def open_url(self, url: str) -> str:
        self.safety.check()
        clean = url.strip()
        if not clean:
            raise SafetyViolation("URL cannot be empty.")
        if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", clean):
            clean = "https://" + clean
        parsed = urlparse(clean)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise SafetyViolation(f"Only valid http/https URLs are allowed (got {url!r}).")
        if not webbrowser.open(clean, new=2):
            raise RuntimeError("The default browser did not accept the URL.")
        return clean

    def wait(self, seconds: float) -> float:
        clamped = max(0.05, min(15.0, float(seconds)))
        self.safety.sleep_interruptible(clamped)
        return clamped
