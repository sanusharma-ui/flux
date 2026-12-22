"""Opt-in native smoke test. Run from repo root with python tests/manual_windows_click.py."""
import ctypes
from ctypes import wintypes
from pathlib import Path
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.os_control.executor import OSExecutor
from backend.os_control.windows_input import WindowsController, MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP


def main():
    api = ctypes.WinDLL("user32")
    api.CreateWindowExW.restype = wintypes.HWND
    api.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p,
    ]
    api.GetForegroundWindow.restype = wintypes.HWND
    api.WindowFromPoint.argtypes = [wintypes.POINT]
    api.WindowFromPoint.restype = wintypes.HWND
    title = "FLUX isolated input check"
    label = "Toggle FLUX test indicator"
    window = api.CreateWindowExW(0, "STATIC", title, 0x10CF0000, 120, 120, 500, 240,
                                 None, None, None, None)
    # WS_CHILD | WS_VISIBLE | BS_AUTOCHECKBOX
    button = api.CreateWindowExW(0, "BUTTON", label, 0x50000003, 50, 50, 300, 60,
                                 window, None, None, None)
    if not window or not button:
        raise RuntimeError("Cannot create test controls")
    api.SetForegroundWindow(wintypes.HWND(window))
    results = []

    class IsolatedController(WindowsController):
        def _send_inputs(self, items):
            point = wintypes.POINT(*self.get_cursor_pos())
            if all(item.mi.dwFlags == MOUSEEVENTF_LEFTUP for item in items):
                return super()._send_inputs(items)
            pressing = any(item.mi.dwFlags & MOUSEEVENTF_LEFTDOWN for item in items)
            if api.GetForegroundWindow() != window or (pressing and api.WindowFromPoint(point) != button):
                raise RuntimeError("Input outside the test checkbox blocked")
            super()._send_inputs(items)

    def run():
        controller = IsolatedController()
        if api.GetForegroundWindow() != window:
            return
        executor = OSExecutor(controller=controller)
        found = executor.execute("find_ui_elements", {"query": label})
        print("Exact controls:", found.get("exact_count"))
        if found.get("exact_count") != 1 or api.GetForegroundWindow() != window:
            return
        results.append(executor.execute("click_element", {"query": label}))

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    msg = wintypes.MSG()
    deadline = time.monotonic() + 12
    try:
        while time.monotonic() < deadline:
            while api.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                api.TranslateMessage(ctypes.byref(msg))
                api.DispatchMessageW(ctypes.byref(msg))
            if not worker.is_alive():
                break
            time.sleep(0.005)
        checked = api.SendMessageW(wintypes.HWND(button), 0xF0, 0, 0) == 1
        print("Delivered:", bool(results and results[0]["ok"]), "Native checkbox checked:", checked)
        readback = results[0].get("observed_state") if results else None
        print("FLUX readback:", readback)
        if not results or not results[0]["ok"] or not checked or readback != "on":
            raise RuntimeError(results[0].get("error", "No checkbox change") if results else "Focus or lookup failed")
    finally:
        api.DestroyWindow(wintypes.HWND(window))


if __name__ == "__main__":
    main()
