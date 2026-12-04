"""Keep the owned Windows -cfi worker's main window out of the Maya desktop."""

import ctypes
from ctypes import wintypes


class _Placement(ctypes.Structure):
    _fields_ = [("length", wintypes.UINT), ("flags", wintypes.UINT),
                ("showCmd", wintypes.UINT), ("ptMinPosition", wintypes.POINT),
                ("ptMaxPosition", wintypes.POINT), ("rcNormalPosition", wintypes.RECT)]


class BackgroundWindow:
    def __init__(self, pid):
        self.pid = pid
        self.handle = None
        self.primed = False
        self.user = ctypes.WinDLL("user32")
        self.callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        self.user.EnumWindows.argtypes = [self.callback, wintypes.LPARAM]
        self.user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        self.user.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
        self.user.GetWindow.restype = wintypes.HWND
        self.user.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        self.user.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        self.user.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        self.user.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.LONG]
        self.user.IsWindowVisible.argtypes = [wintypes.HWND]
        self.user.GetWindowPlacement.argtypes = [wintypes.HWND, ctypes.POINTER(_Placement)]
        self.user.SetWindowPlacement.argtypes = [wintypes.HWND, ctypes.POINTER(_Placement)]
        self.user.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]

    def _owned(self, hwnd):
        pid = wintypes.DWORD()
        self.user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value == self.pid

    def _find_main(self, hwnd, unused):
        # Leave owned popups (including the license manager) and dialogs alone.
        if not self._owned(hwnd) or self.user.GetWindow(hwnd, 4):  # GW_OWNER
            return True
        # Main frame has a system menu, sizing border and both min/max buttons.
        frame = 0x000F0000
        if self.user.GetWindowLongW(hwnd, -16) & frame != frame:
            return True
        title = ctypes.create_unicode_buffer(512)
        self.user.GetWindowTextW(hwnd, title, len(title))
        if "rizomuv" not in title.value.lower():
            klass = ctypes.create_unicode_buffer(80)
            self.user.GetClassNameW(hwnd, klass, len(klass))
            if title.value.strip() or klass.value not in ("wxWindowNR", "Qt5QWindowIcon", "Qt6QWindowIcon"):
                return True
        self.handle = hwnd
        return False

    def update(self):
        if not self.handle or not self._owned(self.handle):
            self.handle = None
            self.primed = False
            self.user.EnumWindows(self.callback(self._find_main), 0)
            if not self.handle:
                return
            index = -20  # GWL_EXSTYLE
            style = self.user.GetWindowLongW(self.handle, index)
            toolwindow, noactivate, appwindow = 0x80, 0x08000000, 0x40000
            self.user.SetWindowLongW(self.handle, index, (style | toolwindow | noactivate) & ~appwindow)
        if self.primed:
            if self.user.IsWindowVisible(self.handle):
                self.user.ShowWindowAsync(self.handle, 0)
            return
        title = ctypes.create_unicode_buffer(512)
        self.user.GetWindowTextW(self.handle, title, len(title))
        if "rizomuv" not in title.value.lower():
            return
        # 2022 needs a real show event for -cfi. Place the minimized icon at
        # Windows' offscreen parking position so even the transition is hidden.
        self.primed = True
        placement = _Placement()
        placement.length = ctypes.sizeof(placement)
        if self.user.GetWindowPlacement(self.handle, ctypes.byref(placement)):
            placement.flags |= 0x0005  # WPF_SETMINPOSITION | WPF_ASYNCWINDOWPLACEMENT
            placement.ptMinPosition = wintypes.POINT(-32000, -32000)
            placement.showCmd = 7  # SW_SHOWMINNOACTIVE
            placed = self.user.SetWindowPlacement(self.handle, ctypes.byref(placement))
        else:
            placed = False
        if not placed:
            self.user.ShowWindowAsync(self.handle, 7)
        self.user.ShowWindowAsync(self.handle, 0)  # SW_HIDE
