"""Track Windows Terminal windows created by Agent launchers."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import os
import re
import threading
import time
import uuid


def window_marker(identifier):
    return f"ProxyDesk-Agent-{identifier}"


def managed_launcher(text, identifier):
    # Preserve the batch file's setup, argument quoting and %~dp0 resolution.
    pattern = r"(?im)^([ \t]*)wt\.exe[ \t]+(?:new-tab[ \t]+)?(?=(?:--inheritEnvironment[ \t]+)?-d[ \t]+[^\r\n]*use-proxy-new\.ps1)"
    marker = window_marker(identifier)
    result, count = re.subn(pattern, rf"\g<1>wt.exe -w {marker} new-tab --title {marker} --useApplicationTitle ", text)
    return result if count == 1 else None


class FlashInfo(ctypes.Structure):
    _fields_ = [("size", wintypes.UINT), ("hwnd", wintypes.HWND), ("flags", wintypes.DWORD),
                ("count", wintypes.UINT), ("timeout", wintypes.DWORD)]


class WindowsDesktop:
    def __init__(self):
        user = ctypes.WinDLL("user32", use_last_error=True)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        hwnd, handle, boolean = wintypes.HWND, wintypes.HANDLE, wintypes.BOOL
        self.enum_proc = ctypes.WINFUNCTYPE(boolean, hwnd, wintypes.LPARAM)
        self.event_proc = ctypes.WINFUNCTYPE(None, handle, wintypes.DWORD, hwnd, wintypes.LONG,
                                               wintypes.LONG, wintypes.DWORD, wintypes.DWORD)

        def bind(library, name, result, *arguments):
            function = getattr(library, name)
            function.restype, function.argtypes = result, arguments
            return function

        self.enumerate = bind(user, "EnumWindows", boolean, self.enum_proc, wintypes.LPARAM)
        self.get_class = bind(user, "GetClassNameW", ctypes.c_int, hwnd, wintypes.LPWSTR, ctypes.c_int)
        self.get_title = bind(user, "GetWindowTextW", ctypes.c_int, hwnd, wintypes.LPWSTR, ctypes.c_int)
        self.window_process = bind(user, "GetWindowThreadProcessId", wintypes.DWORD, hwnd, ctypes.POINTER(wintypes.DWORD))
        self.get_property = bind(user, "GetPropW", handle, hwnd, wintypes.LPCWSTR)
        self.set_property = bind(user, "SetPropW", boolean, hwnd, wintypes.LPCWSTR, handle)
        self.is_iconic = bind(user, "IsIconic", boolean, hwnd)
        self.show_window = bind(user, "ShowWindowAsync", boolean, hwnd, ctypes.c_int)
        self.foreground = bind(user, "SetForegroundWindow", boolean, hwnd)
        self.active_window = bind(user, "GetForegroundWindow", hwnd)
        self.flash = bind(user, "FlashWindowEx", boolean, ctypes.POINTER(FlashInfo))
        self.set_hook = bind(user, "SetWinEventHook", handle, wintypes.DWORD, wintypes.DWORD, wintypes.HMODULE,
                             self.event_proc, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD)
        self.unhook = bind(user, "UnhookWinEvent", boolean, handle)
        self.wait_messages = bind(user, "MsgWaitForMultipleObjects", wintypes.DWORD, wintypes.DWORD,
                                  ctypes.POINTER(handle), boolean, wintypes.DWORD, wintypes.DWORD)
        self.peek_message = bind(user, "PeekMessageW", boolean, ctypes.POINTER(wintypes.MSG), hwnd,
                                 wintypes.UINT, wintypes.UINT, wintypes.UINT)
        self.dispatch_message = bind(user, "DispatchMessageW", wintypes.LPARAM, ctypes.POINTER(wintypes.MSG))
        self.new_event = bind(kernel, "CreateEventW", handle, wintypes.LPVOID, boolean, boolean, wintypes.LPCWSTR)
        self.set_event = bind(kernel, "SetEvent", boolean, handle)
        self.close_handle = bind(kernel, "CloseHandle", boolean, handle)
        self.open_process = bind(kernel, "OpenProcess", handle, wintypes.DWORD, boolean, wintypes.DWORD)
        self.process_image = bind(kernel, "QueryFullProcessImageNameW", boolean, handle, wintypes.DWORD,
                                  wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))

    def terminal(self, hwnd):
        name = ctypes.create_unicode_buffer(96)
        self.get_class(hwnd, name, len(name))
        return name.value == "CASCADIA_HOSTING_WINDOW_CLASS"

    def title(self, hwnd):
        title = ctypes.create_unicode_buffer(1024)
        self.get_title(hwnd, title, len(title))
        return title.value

    def terminals(self):
        handles = []

        @self.enum_proc
        def collect(hwnd, _):
            if self.terminal(hwnd):
                handles.append(hwnd)
            return True

        self.enumerate(collect, 0)
        return handles

    def owns(self, hwnd, identifier):
        return self.get_property(hwnd, window_marker(identifier)) == 1

    def bind(self, hwnd, identifier):
        return self.set_property(hwnd, window_marker(identifier), 1)

    def owner_executable(self, hwnd):
        pid = wintypes.DWORD()
        self.window_process(hwnd, ctypes.byref(pid))
        process = self.open_process(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not process:
            return None
        try:
            image = ctypes.create_unicode_buffer(32768)
            length = wintypes.DWORD(len(image))
            return image.value if self.process_image(process, 0, image, ctypes.byref(length)) else None
        finally:
            self.close_handle(process)

    def focus(self, hwnd):
        if self.is_iconic(hwnd):
            self.show_window(hwnd, 9)  # SW_RESTORE
        if self.active_window() != hwnd:
            self.foreground(hwnd)
        return self.active_window() == hwnd

    def flash_window(self, hwnd):
        info = FlashInfo(ctypes.sizeof(FlashInfo), hwnd, 2, 4, 0)  # FLASHW_TRAY
        self.flash(ctypes.byref(info))

    def hooks(self, on_foreground):
        @self.event_proc
        def receive(_hook, event, hwnd, *_):
            if event == 0x0003 and hwnd:  # EVENT_SYSTEM_FOREGROUND
                on_foreground(hwnd)

        hooks = [self.set_hook(event, event, None, receive, 0, 0, 0)
                 for event in (0x0003, 0x8000, 0x8001, 0x800C)]
        return receive, hooks

    def wait(self, milliseconds):
        self.wait_messages(0, None, False, milliseconds, 0x04FF)  # QS_ALLINPUT
        message = wintypes.MSG()
        while self.peek_message(ctypes.byref(message), None, 0, 0, 1):  # PM_REMOVE
            self.dispatch_message(ctypes.byref(message))


class AgentWindows:
    def __init__(self, registry, write, tab_titles, desktop=None):
        self.registry, self.write, self.tab_titles = registry, write, tab_titles
        self.desktop = desktop if desktop is not None else WindowsDesktop() if os.name == "nt" else None
        self.condition = threading.Condition()
        self.pending = {}
        self.managed = {}
        self.last_active = None
        self.snapshot = []
        self.version = 0
        self.thread = None
        self.closed = False
        self.tab_cache = {}
        self.tab_checked = 0
        if self.desktop:
            try:
                saved = json.loads(registry.read_text("utf-8"))
                for row in saved:
                    if (isinstance(row, dict) and re.fullmatch(r"[0-9a-f]{32}", row.get("id", ""))
                            and isinstance(row.get("hwnd"), int) and isinstance(row.get("file"), str)
                            and isinstance(row.get("started"), int) and self.desktop.owns(row["hwnd"], row["id"])):
                        self.managed[row["id"]] = row
            except (OSError, ValueError, TypeError):
                pass

    def start(self):
        with self.condition:
            if self.desktop and not self.thread and not self.closed:
                self.thread = threading.Thread(target=self.watch, daemon=True, name="agent-windows")
                self.thread.start()

    def launch(self, file, identifier):
        handle = self.desktop.new_event(None, True, False, "Local\\" + window_marker(identifier))
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        with self.condition:
            self.pending[identifier] = ({"id": identifier, "file": file, "started": time.time_ns() // 1_000_000},
                                        time.monotonic() + 15, handle)
        self.start()

    def cancel(self, identifier):
        with self.condition:
            pending = self.pending.pop(identifier, None)
            if pending:
                self.desktop.close_handle(pending[2])

    def changes(self, version, timeout):
        self.start()
        with self.condition:
            self.condition.wait_for(lambda: self.closed or self.version != version, timeout)
            return self.version, self.snapshot, self.closed

    def publish(self, current):
        if current != self.snapshot:
            self.snapshot = current
            self.version += 1
            self.condition.notify_all()

    def rename(self, identifier, alias):
        with self.condition:
            row = self.managed.get(identifier)
            if not row or not self.desktop.owns(row["hwnd"], identifier):
                return False
            if row.get("alias", "") != alias:
                updated = dict(row, alias=alias)
                self.write(self.registry, [updated if key == identifier else item for key, item in self.managed.items()])
                self.managed[identifier] = updated
                self.publish([dict(item, alias=alias) if item["id"] == identifier else item for item in self.snapshot])
            return True

    def focus(self, identifier, summon):
        with self.condition:
            row = self.managed.get(identifier)
        if not row or not self.desktop.owns(row["hwnd"], identifier):
            return None
        hwnd = row["hwnd"]
        if self.desktop.focus(hwnd):
            return True
        if not self.desktop.owns(hwnd, identifier):
            return None
        if summon(identifier, hwnd):
            # Windows Terminal dispatches the command after its launcher returns.
            deadline = time.monotonic() + 0.65
            while time.monotonic() < deadline and self.desktop.owns(hwnd, identifier):
                if self.desktop.active_window() == hwnd:
                    return True
                time.sleep(0.025)
        if not self.desktop.owns(hwnd, identifier):
            return None
        self.desktop.flash_window(hwnd)
        return False

    def close(self):
        with self.condition:
            self.closed = True
            self.condition.notify_all()

    def remember_foreground(self, hwnd):
        # A quick switch back to the browser can happen between scans.
        for identifier, row in self.managed.items():
            if row["hwnd"] == hwnd:
                self.last_active = identifier
                break

    def watch(self):
        receive, hooks = self.desktop.hooks(self.remember_foreground)
        try:
            while not self.closed:
                self.scan()
                self.desktop.wait(150 if self.pending else 750)
        finally:
            for hook in filter(None, hooks):
                self.desktop.unhook(hook)
            for identifier in list(self.pending):
                self.cancel(identifier)

    def scan(self):
        with self.condition:
            pending = list(self.pending)
            tracked = [row["hwnd"] for row in self.managed.values()]
        handles = self.desktop.terminals() if pending else tracked
        titles = {hwnd: self.desktop.title(hwnd) for hwnd in handles}
        generic = {hwnd for hwnd, title in titles.items() if title.casefold() in ("", "windows terminal", "windows terminal preview")}
        now = time.monotonic()
        if generic and now - self.tab_checked >= (0.4 if pending else 1):
            self.tab_cache = self.tab_titles(generic)
            self.tab_checked = now
        titles.update({hwnd: self.tab_cache[hwnd] for hwnd in generic if hwnd in self.tab_cache})
        with self.condition:
            if self.closed:
                return
            before = set(self.managed)
            markers = {match[0]: hwnd for hwnd, title in titles.items()
                       if (match := re.search(r"ProxyDesk-Agent-[0-9a-f]{32}\b", title))}
            for identifier, (row, deadline, event) in list(self.pending.items()):
                hwnd = markers.get(window_marker(identifier))
                if hwnd and self.desktop.bind(hwnd, identifier):
                    self.managed[identifier] = dict(row, hwnd=hwnd)
                    self.desktop.set_event(event)
                    self.cancel(identifier)
                elif now >= deadline:
                    self.cancel(identifier)
            foreground = self.desktop.active_window()
            self.remember_foreground(foreground)
            current = []
            for identifier, row in list(self.managed.items()):
                hwnd = row["hwnd"]
                if not self.desktop.owns(hwnd, identifier):
                    del self.managed[identifier]
                    continue
                title = titles.get(hwnd, "")
                if not title or window_marker(identifier) in title:
                    title = row["file"].replace("\\", "/").rsplit("/", 1)[-1]
                current.append({key: row[key] for key in ("id", "file", "started")} | {
                    "title": title, "alias": row.get("alias", ""),
                    "foreground": hwnd == foreground, "lastActive": identifier == self.last_active,
                })
            if self.last_active not in self.managed:
                self.last_active = None
            current.sort(key=lambda row: (row["started"], row["id"]), reverse=True)
            if set(self.managed) != before:
                try:
                    self.write(self.registry, list(self.managed.values()))
                except OSError:
                    pass  # The in-memory list remains available if the workspace is read-only.
            self.publish(current)
