# -*- coding: utf-8 -*-
"""Verify a source listener PID using its image and process creation time."""
import ctypes
import ctypes.wintypes as wt
import json
import os
import tempfile


def _api():
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    api.OpenProcess.restype = wt.HANDLE
    api.CloseHandle.argtypes = [wt.HANDLE]
    api.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR,
                                              ctypes.POINTER(wt.DWORD)]
    api.QueryFullProcessImageNameW.restype = wt.BOOL
    api.GetProcessTimes.argtypes = [wt.HANDLE] + [ctypes.POINTER(wt.FILETIME)] * 4
    api.GetProcessTimes.restype = wt.BOOL
    api.TerminateProcess.argtypes = [wt.HANDLE, wt.UINT]
    api.TerminateProcess.restype = wt.BOOL
    return api


def _identity(api, handle, pid):
    image = ctypes.create_unicode_buffer(32768)
    size = wt.DWORD(len(image))
    created, exited, kernel, user = (wt.FILETIME() for _ in range(4))
    if (not api.QueryFullProcessImageNameW(handle, 0, image, ctypes.byref(size))
            or not api.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                                       ctypes.byref(kernel), ctypes.byref(user))):
        raise OSError("无法读取监听进程身份")
    return {"pid": pid, "image": os.path.normcase(os.path.abspath(image.value)),
            "created": (created.dwHighDateTime << 32) | created.dwLowDateTime}


def write_identity(pid_file, pid):
    api = _api()
    handle = api.OpenProcess(0x1000, False, pid)
    if not handle:
        raise OSError("无法核验当前监听进程")
    try:
        record = _identity(api, handle, pid)
    finally:
        api.CloseHandle(handle)
    target = pid_file + ".identity"
    fd, temporary = tempfile.mkstemp(prefix=".listener-", dir=os.path.dirname(target))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(record, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def matches_identity(pid_file, pid, terminate=False):
    """Only stop the exact recorded process, including after PID reuse."""
    try:
        with open(pid_file + ".identity", encoding="utf-8") as stream:
            expected = json.load(stream)
        if not isinstance(expected, dict) or expected.get("pid") != pid:
            return False
        api = _api()
        handle = api.OpenProcess(0x1000 | (0x0001 if terminate else 0), False, pid)
        if not handle:
            return False
        try:
            if _identity(api, handle, pid) != expected:
                return False
            return bool(api.TerminateProcess(handle, 0)) if terminate else True
        finally:
            api.CloseHandle(handle)
    except (OSError, ValueError, TypeError):
        return False


def remove_identity(pid_file, pid):
    try:
        with open(pid_file + ".identity", encoding="utf-8") as stream:
            record = json.load(stream)
        if isinstance(record, dict) and record.get("pid") == pid:
            os.unlink(pid_file + ".identity")
    except (OSError, ValueError):
        pass
