"""Read Windows monitor geometry in physical pixels for projector output.

Only the current process' DPI mode is adjusted. Display topology, resolution and
Windows settings are never changed.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import os
import re


@dataclass(frozen=True)
class Display:
    index: int
    name: str
    x: int
    y: int
    width: int
    height: int
    primary: bool


def enable_dpi_awareness():
    """Use native display pixels before creating any OpenCV/Tk windows."""
    if os.name != 'nt':
        return
    user32 = ctypes.WinDLL('user32', use_last_error=True)
    try:
        set_context = user32.SetProcessDpiAwarenessContext
        set_context.argtypes = [ctypes.c_void_p]
        set_context.restype = wintypes.BOOL
        if set_context(ctypes.c_void_p(-4)):
            return
        # ERROR_ACCESS_DENIED means the process DPI mode was already selected.
        if ctypes.get_last_error() == 5:
            return
    except AttributeError:
        pass
    try:
        shcore = ctypes.WinDLL('shcore')
        shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
        shcore.SetProcessDpiAwareness.restype = ctypes.c_long
        shcore.SetProcessDpiAwareness(2)
    except (OSError, AttributeError):
        user32.SetProcessDPIAware()


def _display_sort_key(name):
    return tuple(int(part) if part.isdigit() else part.casefold()
                 for part in re.split(r'(\d+)', name))


def list_displays() -> list[Display]:
    """Return active extended desktop monitors, numbered in device-name order."""
    if os.name != 'nt':
        raise OSError('Automatic projector display selection requires Windows.')
    enable_dpi_awareness()
    user32 = ctypes.WinDLL('user32', use_last_error=True)

    class MonitorInfo(ctypes.Structure):
        _fields_ = [('cbSize', wintypes.DWORD), ('rcMonitor', wintypes.RECT),
                    ('rcWork', wintypes.RECT), ('dwFlags', wintypes.DWORD),
                    ('szDevice', wintypes.WCHAR * 32)]

    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR,
                                      wintypes.HDC, ctypes.POINTER(wintypes.RECT),
                                      wintypes.LPARAM)
    user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MonitorInfo)]
    user32.GetMonitorInfoW.restype = wintypes.BOOL
    user32.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT),
                                         callback_type, wintypes.LPARAM]
    user32.EnumDisplayMonitors.restype = wintypes.BOOL
    found, errors = [], []

    def collect(handle, _dc, _rect, _data):
        info = MonitorInfo()
        info.cbSize = ctypes.sizeof(info)
        if not user32.GetMonitorInfoW(handle, ctypes.byref(info)):
            errors.append(ctypes.get_last_error())
            return False
        rect = info.rcMonitor
        found.append((info.szDevice, rect.left, rect.top, rect.right - rect.left,
                      rect.bottom - rect.top, bool(info.dwFlags & 1)))
        return True

    callback = callback_type(collect)
    if not user32.EnumDisplayMonitors(None, None, callback, 0) or errors:
        raise OSError(errors[0] if errors else ctypes.get_last_error(),
                      'Could not enumerate Windows displays.')
    return [Display(index, *values) for index, values in
            enumerate(sorted(found, key=lambda value: _display_sort_key(value[0])), 1)]


def choose_display(index=None) -> Display:
    """Choose an explicit secondary monitor, or the only secondary monitor."""
    displays = list_displays()
    if index is not None:
        matches = [display for display in displays if display.index == index]
        if len(matches) != 1:
            raise ValueError(f'Display {index} is not connected. Use --list-displays.')
        selected = matches[0]
        if selected.primary:
            raise ValueError('The primary display is reserved for camera controls. Choose an extended secondary display.')
        return selected
    secondary = [display for display in displays if not display.primary]
    if not secondary:
        raise ValueError('No extended secondary display found. Connect the projector and select Extend in Windows.')
    if len(secondary) != 1:
        raise ValueError('Multiple secondary displays found. Select the projector with --display and --list-displays.')
    return secondary[0]
