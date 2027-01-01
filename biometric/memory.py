"""The memory this process holds, read without any extra package."""

import os
import sys


def rss_kb(pid=None):
    """Resident memory in KB of this process, or of the process ``pid``; 0 when it cannot be read."""
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            class Counters(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                ] + [
                    (name, ctypes.c_size_t)
                    for name in (
                        "PeakWorkingSetSize",
                        "WorkingSetSize",
                        "QuotaPeakPagedPoolUsage",
                        "QuotaPagedPoolUsage",
                        "QuotaPeakNonPagedPoolUsage",
                        "QuotaNonPagedPoolUsage",
                        "PagefileUsage",
                        "PeakPagefileUsage",
                    )
                ]

            counters = Counters()
            counters.cb = ctypes.sizeof(counters)
            kernel = ctypes.windll.kernel32
            kernel.GetCurrentProcess.restype = wintypes.HANDLE
            info = ctypes.WinDLL("psapi").GetProcessMemoryInfo
            info.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
            info.restype = wintypes.BOOL
            kernel.OpenProcess.restype = wintypes.HANDLE
            handle = (
                kernel.GetCurrentProcess()
                if not pid
                else kernel.OpenProcess(0x1000, False, int(pid))
            )
            if not handle:
                return 0
            try:
                ok = info(handle, ctypes.byref(counters), counters.cb)
            finally:
                if pid:
                    kernel.CloseHandle(handle)
            return counters.WorkingSetSize // 1024 if ok else 0
        if sys.platform.startswith("linux"):
            with open(f"/proc/{pid or 'self'}/statm") as handle:
                return (
                    int(handle.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") // 1024
                )
        if pid:
            return 0
        import resource

        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss  # bytes on macOS
        return peak // 1024
    except Exception:
        return 0


def label(kb):
    """KB as "42.5 MB", or "Unknown" when it was not read."""
    return f"{kb / 1024:.1f} MB" if kb else "Unknown"
