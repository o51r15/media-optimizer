"""Native status window shown by the Windows tray before the local site can respond."""

from __future__ import annotations

import contextlib
import ctypes
from ctypes import wintypes

import pywintypes
import win32api
import win32con as wc
import win32gui as gui

_HIDE = 101
_SET_PROGRESS = wc.WM_USER + 2  # PBM_SETPOS


class StartupWindow:
    """All window work stays on the tray's message thread. Closing just hides the window."""

    def __init__(self, class_name: str, icon: int):
        gui.InitCommonControls()
        spec = gui.WNDCLASS()
        spec.hInstance = win32api.GetModuleHandle(None)
        spec.lpszClassName = class_name + "Startup"
        spec.hIcon = icon
        spec.hCursor = gui.LoadCursor(0, wc.IDC_ARROW)
        spec.hbrBackground = wc.COLOR_BTNFACE + 1
        spec.lpfnWndProc = {wc.WM_CLOSE: self.hide, wc.WM_COMMAND: self._command}
        gui.RegisterClass(spec)
        dpi = ctypes.windll.user32.GetDpiForSystem()

        def px(n):
            return round(n * dpi / 96)

        bounds = win32api.GetMonitorInfo(win32api.MonitorFromPoint(gui.GetCursorPos(), 2))["Work"]
        left, top, right, bottom = bounds
        style = wc.WS_CAPTION | wc.WS_SYSMENU | wc.WS_MINIMIZEBOX
        rect = wintypes.RECT(0, 0, px(474), px(234))
        ctypes.windll.user32.AdjustWindowRect(ctypes.byref(rect), style, False)
        w, h = rect.right - rect.left, rect.bottom - rect.top
        self.window = gui.CreateWindowEx(
            wc.WS_EX_APPWINDOW, spec.lpszClassName, "Media Optimizer", style,
            max(left, (left + right - w) // 2), max(top, (top + bottom - h) // 2),
            w, h, 0, 0, spec.hInstance, None)
        self.fonts = []

        def font(size, weight):
            f = gui.LOGFONT()
            f.lfFaceName, f.lfHeight, f.lfWeight = "Segoe UI", -px(size), weight
            handle = gui.CreateFontIndirect(f)
            self.fonts.append(handle)
            return handle

        normal, bold = font(14, 400), font(19, 600)

        def control(kind, text, x, y, width, height, flags=0, number=0):
            handle = gui.CreateWindowEx(
                0, kind, text, wc.WS_VISIBLE | wc.WS_CHILD | flags, px(x), px(y), px(width), px(height),
                self.window, number, spec.hInstance, None)
            gui.SendMessage(handle, wc.WM_SETFONT, normal, True)
            return handle

        self.heading = control("STATIC", "Starting Media Optimizer", 22, 17, 430, 30)
        gui.SendMessage(self.heading, wc.WM_SETFONT, bold, True)
        self.detail = control("STATIC", "", 22, 54, 430, 25, wc.SS_NOPREFIX | wc.SS_ENDELLIPSIS)
        self.bar = control("msctls_progress32", "", 22, 88, 430, 10)
        self.count = control("STATIC", "", 22, 107, 430, 22)
        self.note = control("STATIC", "", 22, 134, 430, 45)
        control("BUTTON", "Hide", 358, 185, 94, 31, wc.BS_PUSHBUTTON | wc.WS_TABSTOP, _HIDE)
        self.update(None)

    def update(self, progress: tuple[str, int, int] | None, failed: bool = False):
        title, done, total = progress or ("", 0, 0)
        percent = min(100, done * 100 // total) if total else 0
        if failed:
            heading = "Media Optimizer couldn’t start"
            title, count = "See app.log in the Media Optimizer logs folder.", ""
            note = "Keep the original, converted file and any recovery copies until you have checked them."
        elif progress:
            heading = "The previous session was interrupted"
            count = (f"Verifying file   {percent}%   ·   {done / 2**30:.1f} of {total / 2**30:.1f} GB"
                     if total else "Checking the interrupted operation…")
            note = ("Please wait and keep your drives connected. "
                    "The dashboard will open automatically when recovery finishes.")
        else:
            heading, title = "Starting Media Optimizer", "Preparing the dashboard…"
            count = ""
            note = "You can hide this window. The dashboard will open automatically."
        gui.SetWindowText(self.heading, heading)
        gui.SetWindowText(self.detail, title)
        gui.SetWindowText(self.count, count)
        gui.SetWindowText(self.note, note)
        gui.ShowWindow(self.bar, wc.SW_SHOW if total and not failed else wc.SW_HIDE)
        gui.SendMessage(self.bar, _SET_PROGRESS, percent, 0)

    def show(self):
        gui.ShowWindow(self.window, wc.SW_RESTORE if gui.IsIconic(self.window) else wc.SW_SHOW)
        with contextlib.suppress(pywintypes.error):
            gui.SetForegroundWindow(self.window)

    def hide(self, *_):
        gui.ShowWindow(self.window, wc.SW_HIDE)
        return 0

    def _command(self, _window, _message, w, _l):
        if win32api.LOWORD(w) == _HIDE:
            self.hide()
        return 0

    def destroy(self):
        gui.DestroyWindow(self.window)
        for handle in self.fonts:
            gui.DeleteObject(handle)
