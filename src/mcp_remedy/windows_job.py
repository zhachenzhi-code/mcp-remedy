"""Keep descendants of each Windows stdio probe in a separate job."""

from __future__ import annotations

import ctypes
import subprocess
from ctypes import wintypes

_kernel = ctypes.WinDLL("kernel32", use_last_error=True)
_create = _kernel.CreateJobObjectW
_create.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
_create.restype = wintypes.HANDLE
_assign = _kernel.AssignProcessToJobObject
_assign.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
_terminate = _kernel.TerminateJobObject
_terminate.argtypes = [wintypes.HANDLE, wintypes.UINT]
_close = _kernel.CloseHandle
_close.argtypes = [wintypes.HANDLE]


class WindowsJob:
    def __init__(self, proc: subprocess.Popen):
        self.handle = _create(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        # Use Popen's existing process handle to avoid reopening a recycled PID.
        if not _assign(self.handle, int(proc._handle)):
            error = ctypes.get_last_error()
            _close(self.handle)
            self.handle = None
            if proc.poll() is None:
                raise ctypes.WinError(error)

    def close(self) -> None:
        if self.handle:
            try:
                if not _terminate(self.handle, 1):
                    raise ctypes.WinError(ctypes.get_last_error())
            finally:
                _close(self.handle)
                self.handle = None
