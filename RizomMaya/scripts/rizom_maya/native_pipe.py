"""A local, one-way wake-up signal for an owned RizomUV worker."""

import ctypes
from ctypes import wintypes
import msvcrt
import os
import uuid


class WakePipe:
    def __init__(self):
        self.name = r"\\.\pipe\MayaRizom_" + uuid.uuid4().hex
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        create = kernel.CreateNamedPipeW
        create.argtypes = [wintypes.LPCWSTR] + [wintypes.DWORD] * 6 + [wintypes.LPVOID]
        create.restype = wintypes.HANDLE
        # The server only writes. Reject remote clients and never wait for space
        # in the pipe on Maya's UI thread. The first local reader connects on open.
        outbound_first_instance = 0x00000002 | 0x00080000
        reject_remote_nowait = 0x00000008 | 0x00000001
        handle = create(self.name, outbound_first_instance, reject_remote_nowait,
                        1, 64, 64, 0, None)
        if handle == ctypes.c_void_p(-1).value:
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
