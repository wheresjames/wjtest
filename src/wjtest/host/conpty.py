"""A command on a Windows pseudo console (ConPTY, Windows 10 1809 and later): what pty is on
Linux and macOS, for the host terminal, VM and container terminals, and recorded runs
. Standard library only: the Win32 calls through ctypes.

    t = ConPTY(["powershell.exe", "-NoLogo"], cwd="C:\\\\", cols=120, rows=40)
    t.write(b"dir\\r")
    data = t.read(65536)          # blocking; b"" once the console is closed
    t.resize(100, 30)
    t.wait(); t.close()

The console speaks VT sequences both ways, as a pty's terminal does (xterm.js reads them).
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys

WINDOWS = sys.platform == "win32"

EXTENDED_STARTUPINFO_PRESENT = 0x00080000
CREATE_UNICODE_ENVIRONMENT = 0x00000400
PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE = 0x00020016
STILL_ACTIVE = 259
INFINITE = 0xFFFFFFFF
STARTF_USESTDHANDLES = 0x00000100


def env_block(env: dict[str, str]) -> str:
    """An environment block for CreateProcessW: NAME=value strings, NUL-separated, sorted
    case-insensitively as Windows wants them, ending in two NULs."""
    items = sorted(env.items(), key=lambda kv: kv[0].upper())
    return "".join(f"{k}={v}\0" for k, v in items) + "\0"


def command_line(argv: list[str]) -> str:
    """argv as one Windows command line (the quoting CommandLineToArgvW undoes)."""
    return subprocess.list2cmdline(argv)


if WINDOWS:
    from ctypes import wintypes

    class COORD(ctypes.Structure):
        _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
                    ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
                    ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD), ("dwXCountChars", wintypes.DWORD),
                    ("dwYCountChars", wintypes.DWORD), ("dwFillAttribute", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
                    ("lpReserved2", ctypes.c_void_p), ("hStdInput", wintypes.HANDLE),
                    ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE)]

    class STARTUPINFOEXW(ctypes.Structure):
        _fields_ = [("StartupInfo", STARTUPINFOW), ("lpAttributeList", ctypes.c_void_p)]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                    ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]

    _k = ctypes.WinDLL("kernel32", use_last_error=True)
    _k.CreatePipe.argtypes = [ctypes.POINTER(wintypes.HANDLE), ctypes.POINTER(wintypes.HANDLE), ctypes.c_void_p,
                              wintypes.DWORD]
    _k.CreatePseudoConsole.argtypes = [COORD, wintypes.HANDLE, wintypes.HANDLE, wintypes.DWORD,
                                       ctypes.POINTER(ctypes.c_void_p)]
    _k.CreatePseudoConsole.restype = ctypes.c_long
    _k.ResizePseudoConsole.argtypes = [ctypes.c_void_p, COORD]
    _k.ResizePseudoConsole.restype = ctypes.c_long
    _k.ClosePseudoConsole.argtypes = [ctypes.c_void_p]
    _k.ClosePseudoConsole.restype = None
    _k.InitializeProcThreadAttributeList.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                                     ctypes.POINTER(ctypes.c_size_t)]
    _k.UpdateProcThreadAttribute.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.c_size_t, ctypes.c_void_p,
                                             ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p]
    _k.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
    _k.CreateProcessW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p,
                                  wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR,
                                  ctypes.POINTER(STARTUPINFOEXW), ctypes.POINTER(PROCESS_INFORMATION)]
    _k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _k.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _k.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _k.CloseHandle.argtypes = [wintypes.HANDLE]


class ConPTY:
    """A process on a pseudo console of its own (see the module's docstring)."""

    def __init__(self, argv: list[str], *, cwd: str | None = None, env: dict[str, str] | None = None,
                 cols: int = 120, rows: int = 40):
        if not WINDOWS:
            raise OSError("ConPTY is Windows' (Linux and macOS have pty)")
        import msvcrt
        in_read, in_write = wintypes.HANDLE(), wintypes.HANDLE()
        out_read, out_write = wintypes.HANDLE(), wintypes.HANDLE()
        if not _k.CreatePipe(ctypes.byref(in_read), ctypes.byref(in_write), None, 0) or \
                not _k.CreatePipe(ctypes.byref(out_read), ctypes.byref(out_write), None, 0):
            raise ctypes.WinError(ctypes.get_last_error())
        self.hpc = ctypes.c_void_p()
        hr = _k.CreatePseudoConsole(COORD(cols, rows), in_read, out_write, 0, ctypes.byref(self.hpc))
        # The console has its own handles to these ends now.
        _k.CloseHandle(in_read)
        _k.CloseHandle(out_write)
        if hr != 0:
            _k.CloseHandle(in_write)
            _k.CloseHandle(out_read)
            raise OSError(f"CreatePseudoConsole failed (0x{hr & 0xFFFFFFFF:08x})")
        size = ctypes.c_size_t(0)
        _k.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
        attrs = ctypes.create_string_buffer(size.value)
        try:
            if not _k.InitializeProcThreadAttributeList(attrs, 1, 0, ctypes.byref(size)):
                raise ctypes.WinError(ctypes.get_last_error())
            if not _k.UpdateProcThreadAttribute(attrs, 0, PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE, self.hpc,
                                                ctypes.sizeof(self.hpc), None, None):
                raise ctypes.WinError(ctypes.get_last_error())
            si = STARTUPINFOEXW()
            si.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEXW)
            # No standard handles of ours: a parent whose stdio is redirected (a service, SSH)
            # would hand them down, and the child would write there instead of to the console.
            si.StartupInfo.dwFlags = STARTF_USESTDHANDLES
            si.lpAttributeList = ctypes.cast(attrs, ctypes.c_void_p)
            pi = PROCESS_INFORMATION()
            cmd = ctypes.create_unicode_buffer(command_line(argv))
            block = ctypes.create_unicode_buffer(env_block(env)) if env is not None else None
            if not _k.CreateProcessW(None, cmd, None, None, False,
                                     EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT,
                                     ctypes.cast(block, ctypes.c_void_p) if block is not None else None, cwd,
                                     ctypes.byref(si), ctypes.byref(pi)):
                err = ctypes.get_last_error()
                _k.ClosePseudoConsole(self.hpc)
                _k.CloseHandle(in_write)
                _k.CloseHandle(out_read)
                raise ctypes.WinError(err)
        finally:
            _k.DeleteProcThreadAttributeList(attrs)
        _k.CloseHandle(pi.hThread)
        self.hprocess = pi.hProcess
        self.pid = pi.dwProcessId
        self._in = msvcrt.open_osfhandle(in_write.value, os.O_WRONLY | os.O_BINARY)
        self._out = msvcrt.open_osfhandle(out_read.value, os.O_RDONLY | os.O_BINARY)
        self._closed = False
        self.returncode: int | None = None

    def read(self, n: int = 65536) -> bytes:
        """What the console wrote (VT sequences and text), blocking; b"" once it's closed."""
        try:
            return os.read(self._out, n)
        except OSError:
            return b""

    def write(self, data: bytes) -> None:
        """Keys typed into the console (Ctrl+C is b"\\x03": the console makes it the event)."""
        os.write(self._in, data)

    def resize(self, cols: int, rows: int) -> None:
        if not self._closed:
            _k.ResizePseudoConsole(self.hpc, COORD(int(cols), int(rows)))

    def poll(self) -> int | None:
        """Its exit code once it ended (kept: still there after close()), else None."""
        if self.returncode is not None or self._closed:
            return self.returncode
        code = wintypes.DWORD()
        if not _k.GetExitCodeProcess(self.hprocess, ctypes.byref(code)) or code.value == STILL_ACTIVE:
            return None
        self.returncode = code.value
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        """Its exit code, as Popen.wait: TimeoutExpired when it still runs after `timeout`."""
        if not self._closed and self.returncode is None:
            _k.WaitForSingleObject(self.hprocess, INFINITE if timeout is None else int(timeout * 1000))
        code = self.poll()
        if code is None:
            raise subprocess.TimeoutExpired(str(self.pid), timeout or 0)
        return code

    def terminate(self) -> None:
        if self.poll() is None:
            _k.TerminateProcess(self.hprocess, 1)

    def close(self) -> None:
        """The console closed (a reader then gets b""), the process ended if it still runs."""
        if self._closed:
            return
        self.terminate()
        _k.WaitForSingleObject(self.hprocess, 5000)
        self.poll()                              # its exit code, before the handle goes
        self._closed = True
        # ClosePseudoConsole may wait until its last output is read: whoever reads keeps reading.
        _k.ClosePseudoConsole(self.hpc)
        for fd in (self._in, self._out):
            try:
                os.close(fd)
            except OSError:
                pass
        _k.CloseHandle(self.hprocess)
