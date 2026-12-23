"""Narrow, read-only Win32 calls. No variable DLL names, actions or paths."""
import ctypes as C
from .models import SettingsSafetyError


class _Animation(C.Structure):
    _fields_ = [("cbSize", C.c_uint32), ("iMinAnimate", C.c_int32)]


def read_animations():
    spi = C.WinDLL("user32.dll", use_last_error=True, winmode=0x800).SystemParametersInfoW
    spi.argtypes = [C.c_uint32, C.c_uint32, C.POINTER(_Animation), C.c_uint32]
    spi.restype = C.c_int32
    info = _Animation(C.sizeof(_Animation), 0)
    if not spi(0x0048, info.cbSize, C.byref(info), 0):  # SPI_GETANIMATION
        raise C.WinError(C.get_last_error())
    return "on" if info.iMinAnimate else "off"


def read_explorer(setting):
    # SHELLFLAGSTATE is one 32-bit flag word. Read only its first two bits.
    if setting not in ("show_hidden_files", "show_file_extensions"):
        raise SettingsSafetyError("Not an Explorer flag")
    mask = 1 if setting == "show_hidden_files" else 2
    fn = C.WinDLL("shell32.dll", winmode=0x800).SHGetSettings
    fn.argtypes = [C.POINTER(C.c_uint32), C.c_uint32]
    fn.restype = None
    # void API. Start with opposite bits and require convergence.
    first, second = C.c_uint32(0), C.c_uint32(mask)
    fn(C.byref(first), mask)
    fn(C.byref(second), mask)
    if (first.value ^ second.value) & mask:
        raise OSError("Inconsistent shell state")
    return "on" if first.value & mask else "off"
