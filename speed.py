"""
speed.py - asks Windows for the full speed.
Windows 11 runs a program with a minimised or hidden window on the slow, saving part of the processor ("efficiency mode"). For a system that watches cameras
in the background this is wrong: measured on Soham's laptop, one AI look took 222 ms instead of 80 ms, and the live picture was late.
"""
import ctypes
import sys


class _Throttling(ctypes.Structure):
    _fields_ = [("version", ctypes.c_ulong), ("control", ctypes.c_ulong), ("state", ctypes.c_ulong)]


def full_speed():
    """True when Windows agreed. On an older Windows nothing happens, the program works as before."""
    if sys.platform != "win32":
        return False
    try:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        kernel.SetProcessInformation.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong]
        wish = _Throttling(1, 1, 0)                 # version 1, "I decide about the speed", saving off
        return bool(kernel.SetProcessInformation(kernel.GetCurrentProcess(), 4, ctypes.byref(wish), ctypes.sizeof(wish)))
    except (OSError, AttributeError):
        return False
