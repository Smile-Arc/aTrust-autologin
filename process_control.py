# -*- coding: utf-8 -*-
"""Stop only executables in a selected installation directory (Windows, stdlib)."""
import ctypes
import ctypes.wintypes as wt
import os


class _ProcessEntry(ctypes.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD), ("cntUsage", wt.DWORD),
        ("th32ProcessID", wt.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wt.DWORD), ("cntThreads", wt.DWORD),
        ("th32ParentProcessID", wt.DWORD), ("pcPriClassBase", wt.LONG),
        ("dwFlags", wt.DWORD), ("szExeFile", wt.WCHAR * 260),
    ]


def _kernel32():
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
    api.CreateToolhelp32Snapshot.restype = wt.HANDLE
    api.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(_ProcessEntry)]
    api.Process32FirstW.restype = wt.BOOL
    api.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(_ProcessEntry)]
    api.Process32NextW.restype = wt.BOOL
    api.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    api.OpenProcess.restype = wt.HANDLE
    api.QueryFullProcessImageNameW.argtypes = [
        wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
    api.QueryFullProcessImageNameW.restype = wt.BOOL
    api.TerminateProcess.argtypes = [wt.HANDLE, wt.UINT]
    api.TerminateProcess.restype = wt.BOOL
    api.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
    api.WaitForSingleObject.restype = wt.DWORD
    api.CloseHandle.argtypes = [wt.HANDLE]
    api.CloseHandle.restype = wt.BOOL
    return api


def _normalized(path):
    return os.path.normcase(os.path.realpath(os.path.abspath(path)))


def _stop_matching_process(api, pid, expected_path):
    # Query and terminate through the SAME handle, so PID reuse cannot switch
    # the target between checking its image and stopping it.
    handle = api.OpenProcess(0x1000 | 0x0001 | 0x00100000, False, pid)
    if not handle:
        raise OSError("无法核验/停止 pid %d（可能需要同等权限）" % pid)
    try:
        image = ctypes.create_unicode_buffer(32768)
        size = wt.DWORD(len(image))
        if not api.QueryFullProcessImageNameW(handle, 0, image, ctypes.byref(size)):
            raise OSError("无法读取 pid %d 的程序路径" % pid)
        if _normalized(image.value) != _normalized(expected_path):
            return False
        if not api.TerminateProcess(handle, 0):
            raise OSError("无法停止 pid %d" % pid)
        if api.WaitForSingleObject(handle, 10000) != 0:
            raise OSError("等待 pid %d 退出超时" % pid)
        return True
    finally:
        api.CloseHandle(handle)


def stop_processes_in_directory(target, names):
    """Stop matching images in target, never another portable/installed copy.

    Errors are surfaced before callers overwrite/delete locked program files.
    No executable from target is launched while identifying processes.
    """
    target = _normalized(target)
    names = {name.lower() for name in names}
    if any(os.path.basename(name) != name for name in names):
        raise ValueError("进程名不能包含目录")
    api = _kernel32()
    snapshot = api.CreateToolhelp32Snapshot(0x00000002, 0)
    if not snapshot or snapshot == ctypes.c_void_p(-1).value:
        raise OSError("无法枚举进程")
    stopped = []
    try:
        entry = _ProcessEntry()
        entry.dwSize = ctypes.sizeof(entry)
        ok = api.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            name = entry.szExeFile.lower()
            pid = int(entry.th32ProcessID)
            if name in names and pid != os.getpid():
                if _stop_matching_process(api, pid, os.path.join(target, name)):
                    stopped.append(pid)
            ok = api.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        api.CloseHandle(snapshot)
    return stopped


def program_running(target, name):
    """Read-only check used to preserve the listener state across an upgrade."""
    expected = _normalized(os.path.join(target, name))
    api = _kernel32()
    snapshot = api.CreateToolhelp32Snapshot(0x00000002, 0)
    if not snapshot or snapshot == ctypes.c_void_p(-1).value:
        raise OSError("无法枚举进程")
    try:
        entry = _ProcessEntry()
        entry.dwSize = ctypes.sizeof(entry)
        ok = api.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            if entry.szExeFile.lower() == name.lower():
                handle = api.OpenProcess(0x1000, False, int(entry.th32ProcessID))
                if not handle:
                    raise OSError("无法核验现有监听状态")
                try:
                    image = ctypes.create_unicode_buffer(32768)
                    size = wt.DWORD(len(image))
                    if not api.QueryFullProcessImageNameW(handle, 0, image, ctypes.byref(size)):
                        raise OSError("无法读取现有监听路径")
                    if _normalized(image.value) == expected:
                        return True
                finally:
                    api.CloseHandle(handle)
            ok = api.Process32NextW(snapshot, ctypes.byref(entry))
        return False
    finally:
        api.CloseHandle(snapshot)


def stop_descendant_processes(parent_pid, expected_path):
    """Stop verified descendants of a diagnostic bootloader, never other listeners."""
    api = _kernel32()
    snapshot = api.CreateToolhelp32Snapshot(0x00000002, 0)
    if not snapshot or snapshot == ctypes.c_void_p(-1).value:
        raise OSError("无法枚举诊断子进程")
    entries = []
    try:
        entry = _ProcessEntry()
        entry.dwSize = ctypes.sizeof(entry)
        ok = api.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            entries.append((int(entry.th32ProcessID), int(entry.th32ParentProcessID)))
            ok = api.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        api.CloseHandle(snapshot)
    descendants = []
    parents = {parent_pid}
    while parents:
        children = {pid for pid, parent in entries if parent in parents and pid not in descendants}
        if not children:
            break
        descendants.extend(children)
        parents = children
    return [pid for pid in reversed(descendants)
            if _stop_matching_process(api, pid, expected_path)]
