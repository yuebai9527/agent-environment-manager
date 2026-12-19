"""Local Windows listener ownership and Xray status without spawning PowerShell."""

import ctypes as ct
from ctypes import wintypes as w
from datetime import datetime, timezone
import re
import socket


class ProcessEntry(ct.Structure):
    _fields_ = [
        ("size", w.DWORD), ("usage", w.DWORD), ("pid", w.DWORD),
        ("heap", ct.c_size_t), ("module", w.DWORD), ("threads", w.DWORD),
        ("parent", w.DWORD), ("priority", w.LONG), ("flags", w.DWORD),
        ("name", w.WCHAR * 260),
    ]


class UnicodeString(ct.Structure):
    _fields_ = [("length", w.USHORT), ("capacity", w.USHORT), ("address", ct.c_void_p)]


def bind(lib, name, result, *args):
    fn = getattr(lib, name)
    fn.restype, fn.argtypes = result, args
    return fn


kernel = ct.WinDLL("kernel32", use_last_error=True)
tcp_table = bind(ct.WinDLL("iphlpapi"), "GetExtendedTcpTable", w.DWORD,
                 w.LPVOID, w.LPDWORD, w.BOOL, w.DWORD, w.DWORD, w.DWORD)
snapshot = bind(kernel, "CreateToolhelp32Snapshot", w.HANDLE, w.DWORD, w.DWORD)
first = bind(kernel, "Process32FirstW", w.BOOL, w.HANDLE, ct.POINTER(ProcessEntry))
advance = bind(kernel, "Process32NextW", w.BOOL, w.HANDLE, ct.POINTER(ProcessEntry))
open_process = bind(kernel, "OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
close = bind(kernel, "CloseHandle", w.BOOL, w.HANDLE)
image_name = bind(kernel, "QueryFullProcessImageNameW", w.BOOL, w.HANDLE, w.DWORD, w.LPWSTR, w.LPDWORD)
times = bind(kernel, "GetProcessTimes", w.BOOL, w.HANDLE, *([ct.POINTER(ct.c_ulonglong)] * 4))
query_process = bind(ct.WinDLL("ntdll"), "NtQueryInformationProcess", w.LONG,
                     w.HANDLE, w.ULONG, w.LPVOID, w.ULONG, w.LPDWORD)


def listeners(family):
    # TCP_TABLE_OWNER_PID_LISTENER. The table starts with a DWORD row count.
    size = w.DWORD(4096)
    for _ in range(4):
        buffer = ct.create_string_buffer(size.value)
        error = tcp_table(buffer, ct.byref(size), False, family, 3, 0)
        if error != 122:  # ERROR_INSUFFICIENT_BUFFER if the table grew
            break
    if error == 50 and family == socket.AF_INET6:  # IPv6 unavailable
        return
    if error:
        raise ct.WinError(error)
    # MIB_TCPROW_OWNER_PID and MIB_TCP6ROW_OWNER_PID have different layouts.
    stride, start, length, port = (24, 4, 4, 8) if family == socket.AF_INET else (56, 0, 16, 20)
    count = w.DWORD.from_buffer(buffer).value
    if 4 + count * stride > len(buffer):
        raise ValueError("Invalid TCP table size")
    for offset in range(4, 4 + count * stride, stride):
        address = socket.inet_ntop(family, buffer[offset + start:offset + start + length])
        if family == socket.AF_INET6:
            scope = w.DWORD.from_buffer(buffer, offset + 16).value
            if scope:
                address += f"%{scope}"
        yield {"LocalAddress": address,
               "LocalPort": int.from_bytes(buffer[offset + port:offset + port + 2], "big"),
               "OwningProcess": w.DWORD.from_buffer(buffer, offset + stride - 4).value}


def process_index():
    handle = snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if handle == w.HANDLE(-1).value:
        raise ct.WinError(ct.get_last_error())
    try:
        entry = ProcessEntry(size=ct.sizeof(ProcessEntry))
        programs = {}
        ok = first(handle, ct.byref(entry))
        while ok:
            programs[entry.pid] = {"Name": entry.name, "ProcessId": entry.pid,
                                   "ParentProcessId": entry.parent, "ExecutablePath": ""}
            ok = advance(handle, ct.byref(entry))
        if ct.get_last_error() != 18:  # ERROR_NO_MORE_FILES
            raise ct.WinError(ct.get_last_error())
        return programs
    finally:
        close(handle)


def xray_start(handle, pattern):
    # Only inspect Xray's own command line. Nothing from it leaves this function.
    buffer = ct.create_string_buffer(65536 + ct.sizeof(UnicodeString))
    used = w.DWORD()
    if query_process(handle, 60, buffer, len(buffer), ct.byref(used)) < 0:  # ProcessCommandLineInformation
        raise OSError("Cannot determine Xray configuration")
    value = UnicodeString.from_buffer(buffer)
    offset = (value.address or 0) - ct.addressof(buffer)
    if offset < 0 or value.length % 2 or offset + value.length > len(buffer):
        raise ValueError("Invalid command line length")
    if not pattern.search(buffer[offset:offset + value.length].decode("utf-16-le")):
        return None
    stamps = [ct.c_ulonglong() for _ in range(4)]
    if not times(handle, *(ct.byref(item) for item in stamps)):
        raise ct.WinError(ct.get_last_error())
    return datetime.fromtimestamp((stamps[0].value - 116444736000000000) / 10_000_000, timezone.utc).isoformat()


def network_snapshot(config):
    endpoints = [*listeners(socket.AF_INET), *listeners(socket.AF_INET6)]
    programs = process_index()
    pattern = re.compile(r'(?:^|[\s"])' + re.escape(str(config)) + r'(?=$|[\s"])', re.I)
    # Resolve paths only for listeners, their ancestors and Xray, never every desktop process.
    wanted = {p for p, row in programs.items() if row["Name"].lower() == "xray.exe"}
    for item in endpoints:
        pid = item["OwningProcess"]
        visited = set()
        while pid and pid in programs and pid not in visited:
            visited.add(pid)
            pid = programs[pid]["ParentProcessId"]
        wanted.update(visited)
    running = []
    path = ct.create_unicode_buffer(32768)
    for pid in wanted:
        entry = programs[pid]
        is_xray = entry["Name"].lower() == "xray.exe"
        handle = open_process(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            if is_xray:
                raise ct.WinError(ct.get_last_error())
            continue
        try:
            length = w.DWORD(len(path))
            if image_name(handle, 0, path, ct.byref(length)):
                entry["ExecutablePath"] = path.value
            if is_xray and (created := xray_start(handle, pattern)):
                running.append({"pid": pid, "created": created})
        finally:
            close(handle)
    return {"listeners": endpoints, "programs": [programs[pid] for pid in wanted], "processes": running}
