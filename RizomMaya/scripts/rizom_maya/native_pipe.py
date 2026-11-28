"""Local named pipes for sub-millisecond wake-up and completion signaling with RizomUV."""

import ctypes
from ctypes import wintypes
import msvcrt
import os
import threading
import uuid


_INVALID_HANDLE = ctypes.c_void_p(-1).value
_ERROR_PIPE_CONNECTED = 535


def _kernel32():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateNamedPipeW.argtypes = [wintypes.LPCWSTR] + [wintypes.DWORD] * 6 + [wintypes.LPVOID]
    kernel.CreateNamedPipeW.restype = wintypes.HANDLE
    kernel.ConnectNamedPipe.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
    kernel.ConnectNamedPipe.restype = wintypes.BOOL
    kernel.ReadFile.argtypes = [
        wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID,
    ]
    kernel.ReadFile.restype = wintypes.BOOL
    kernel.CancelIoEx.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
    kernel.CancelIoEx.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    return kernel


class WakePipe:
    """Maya -> RizomUV one-way wake-up signal."""

    def __init__(self):
        self.name = r"\\.\pipe\MayaRizom_" + uuid.uuid4().hex
        kernel = _kernel32()
        # The server only writes. Reject remote clients and never wait for space
        # in the pipe on Maya's UI thread. The first local reader connects on open.
        outbound_first_instance = 0x00000002 | 0x00080000
        reject_remote_nowait = 0x00000008 | 0x00000001
        handle = kernel.CreateNamedPipeW(
            self.name, outbound_first_instance, reject_remote_nowait,
            1, 64, 64, 0, None,
        )
        if handle == _INVALID_HANDLE:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            self.fd = msvcrt.open_osfhandle(handle, os.O_BINARY | os.O_WRONLY)
        except OSError:
            kernel.CloseHandle(wintypes.HANDLE(handle))
            raise

    def notify(self):
        if os.write(self.fd, b"!") != 1:
            raise OSError("RizomUV wake-up signal was not delivered")

    def close(self):
        os.close(self.fd)


class ReplyPipe:
    """RizomUV -> Maya completion signal read on a zero-CPU background thread."""

    def __init__(self, on_signal=None):
        self.name = r"\\.\pipe\MayaRizomReply_" + uuid.uuid4().hex
        self._kernel = _kernel32()
        self._on_signal = on_signal
        self._closed = False
        inbound_first_instance = 0x00000001 | 0x00080000
        reject_remote_wait = 0x00000008  # PIPE_TYPE_BYTE | PIPE_WAIT | PIPE_REJECT_REMOTE_CLIENTS
        self._handle = self._kernel.CreateNamedPipeW(
            self.name, inbound_first_instance, reject_remote_wait,
            1, 64, 64, 0, None,
        )
        if self._handle == _INVALID_HANDLE:
            raise ctypes.WinError(ctypes.get_last_error())
        self._thread = threading.Thread(target=self._listen, name="MayaRizomReply", daemon=True)
        self._thread.start()

    def set_callback(self, callback):
        self._on_signal = callback

    def _listen(self):
        handle = wintypes.HANDLE(self._handle)
        ok = self._kernel.ConnectNamedPipe(handle, None)
        if not ok and ctypes.get_last_error() != _ERROR_PIPE_CONNECTED:
            return
        buf = ctypes.create_string_buffer(16)
        read = wintypes.DWORD(0)
        while not self._closed:
            if not self._kernel.ReadFile(handle, buf, 16, ctypes.byref(read), None):
                break
            if read.value == 0:
                break
            cb = self._on_signal
            if cb is not None and not self._closed:
                try:
                    cb()
                except Exception:
                    pass

    def close(self):
        if self._closed:
            return
        self._closed = True
        self._on_signal = None
        handle = wintypes.HANDLE(self._handle)
        try:
            self._kernel.CancelIoEx(handle, None)
        except OSError:
            pass
        self._kernel.CloseHandle(handle)
        self._thread.join(timeout=0.3)
