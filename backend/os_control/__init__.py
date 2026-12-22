"""Windows full PC-control engine: screen capture, native input, window control, UI Automation, and safety."""

from backend.browser_engine.browser_bridge import BrowserCdpBridge
from backend.os_control.executor import GROUNDED_TOOL_DECLARATIONS, OSExecutor, TOOL_DECLARATIONS
from backend.os_control.grounding import GroundedElement, GroundingSnapshot, ScreenGrounder
from backend.os_control.ocr_grounder import WindowsOcrGrounder
from backend.os_control.safety import AbortRequested, SafetyGuard, SafetyViolation
from backend.os_control.screen import CapturedFrame, ScreenCapture, draw_coordinate_grid, region_diff
from backend.os_control.ui_automation import UIAutomationInspector
from backend.os_control.windows_input import WindowsController

__all__ = [
    "AbortRequested",
    "BrowserCdpBridge",
    "CapturedFrame",
    "GROUNDED_TOOL_DECLARATIONS",
    "GroundedElement",
    "GroundingSnapshot",
    "OSExecutor",
    "SafetyGuard",
    "SafetyViolation",
    "ScreenCapture",
    "ScreenGrounder",
    "TOOL_DECLARATIONS",
    "UIAutomationInspector",
    "WindowsController",
    "WindowsOcrGrounder",
    "draw_coordinate_grid",
    "region_diff",
]
