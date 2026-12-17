"""Windows full PC-control engine: screen capture, native input, window control, UI Automation, and safety."""

from backend.os_control.executor import OSExecutor, TOOL_DECLARATIONS
from backend.os_control.safety import AbortRequested, SafetyGuard, SafetyViolation
from backend.os_control.screen import CapturedFrame, ScreenCapture, draw_coordinate_grid
from backend.os_control.ui_automation import UIAutomationInspector
from backend.os_control.windows_input import WindowsController

__all__ = [
    "AbortRequested",
    "CapturedFrame",
    "OSExecutor",
    "SafetyGuard",
    "SafetyViolation",
    "ScreenCapture",
    "TOOL_DECLARATIONS",
    "UIAutomationInspector",
    "WindowsController",
    "draw_coordinate_grid",
]
