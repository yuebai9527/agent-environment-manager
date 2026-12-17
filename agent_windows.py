"""Track Windows Terminal windows created by Agent launchers."""
from __future__ import annotations

from contextlib import closing
import base64
import ctypes
from ctypes import wintypes
from functools import lru_cache
import json
import ntpath
import os
from pathlib import Path, PureWindowsPath
import re
import sqlite3
import threading
import time
import uuid


def window_marker(identifier):
    return f"ProxyDesk-Agent-{identifier}"

COMPOSER_TARGET_PROPERTY = "ProxyDesk-Composer-Target"
COMPOSER_SELECTED_PROPERTY = "ProxyDesk-Composer-Selected"

EMOJI_BASE = r"[\u00a9\u00ae\u203c\u2049\u2122\u2139\u2194-\u21ff\u2300-\u23ff\u25aa-\u27ff\u2934\u2935\u2b00-\u2bff\u3030\u303d\u3297\u3299\U0001f000-\U0001f1e5\U0001f200-\U0001faff]"
EMOJI_PART = EMOJI_BASE + r"\ufe0f?[\U0001f3fb-\U0001f3ff]?"
WINDOW_EMOJI = re.compile(
    rf"(?:{EMOJI_PART}(?:\u200d{EMOJI_PART})*|[\U0001f1e6-\U0001f1ff]{{2}}|[#*0-9]\ufe0f?\u20e3|"
    r"\U0001f3f4[\U000e0061-\U000e007a]+\U000e007f)"
)


@lru_cache(maxsize=1)
def catalog_emoji():
    path = Path(__file__).with_name("static") / "emoji-catalog.json"
    try:
        groups = json.loads(path.read_text("utf-8"))["groups"]
    except (OSError, ValueError, KeyError):
        return frozenset()
    return frozenset(record[0] for rows in groups.values() for record in rows)


def valid_window_emoji(value):
    return isinstance(value, str) and (not value or len(value) <= 32 and
                                      (value in catalog_emoji() or bool(WINDOW_EMOJI.fullmatch(value))))


def valid_window_icon(value):
    if not isinstance(value, str) or (value and len(value) != 8536):
        return False
    if not value:
        return True
    try:
        return len(base64.b64decode(value, validate=True)) == 6400
    except ValueError:
        return False

WINDOW_ARGUMENT_AGENTS = {"codex", "claude", "gemini", "antigravity"}
SESSION_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)
CODEX_RESUME_CWD = re.compile(r"""(?:(?:--config=)|-c)?tui\.resume_cwd\s*=\s*["']?(current|session)["']?""")


def parse_launch_arguments(value):
    if (not isinstance(value, str) or len(value) > 4096
            or any(ord(char) < 32 and char != "\t" or ord(char) == 127 for char in value)):
        raise ValueError("Invalid argument text.")
    if not value.strip():
        return []
    if sum(len(match[1]) % 2 == 0 for match in re.finditer(r'(\\*)"', value)) % 2:
        raise ValueError("Unterminated double quote.")
    split = ctypes.WinDLL("shell32", use_last_error=True).CommandLineToArgvW
    split.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
    split.restype = ctypes.POINTER(wintypes.LPWSTR)
    free = ctypes.WinDLL("kernel32", use_last_error=True).LocalFree
    free.argtypes = [wintypes.HLOCAL]
    free.restype = wintypes.HLOCAL
    count = ctypes.c_int()
    words = split("agent " + value, ctypes.byref(count))
    if not words:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return [words[index] for index in range(1, count.value)]
    finally:
        free(ctypes.cast(words, wintypes.HLOCAL))


def migrate_launch_arguments(row):
    """Convert a legacy UUID into the same command the old launcher used."""
    previous = row.pop("sessionId", "")
    directory = row.pop("sessionCwd", "")
    profile = row.get("profile")
    if ("arguments" not in row and profile and profile[0] in ("codex", "claude", "gemini")
            and isinstance(previous, str)
            and SESSION_UUID.fullmatch(previous)):
        flag = "resume" if profile[0] == "codex" else "--resume"
        row["arguments"] = f"{flag} {previous}"
        if directory:
            row["argumentCwd"] = directory
    row.setdefault("arguments", "")


def display_windows_directory(value):
    if not isinstance(value, str) or "\x00" in value:
        return ""
    if value.upper().startswith("\\\\?\\UNC\\"):
        value = "\\\\" + value[8:]
    elif re.match(r"^\\\\\?\\[a-z]:[\\/]", value, re.I):
        value = value[4:]
    return ntpath.normpath(value) if PureWindowsPath(value).is_absolute() else ""


def codex_record_directory(home, command_line, shell_directory):
    """Resolve the directory of a saved local Codex resume command for display."""
    arguments = parse_launch_arguments(command_line)
    if "--" in arguments:
        arguments = arguments[:arguments.index("--")]
    if any(arg == "--remote" or arg.startswith("--remote=") for arg in arguments):
        return ""
    for index, arg in enumerate(arguments):
        if arg in ("-C", "--cd"):
            directory = arguments[index + 1] if index + 1 < len(arguments) else ""
        elif arg.startswith("--cd="):
            directory = arg.partition("=")[2]
        elif arg.startswith("-C") and len(arg) > 2:
            directory = arg[2:]
        else:
            continue
        if not directory:
            return ""
        return display_windows_directory(ntpath.join(shell_directory, directory))
    if "resume" not in arguments:
        return ""
    mode = next((match[1] for arg in reversed(arguments) if (match := CODEX_RESUME_CWD.fullmatch(arg))), "")
    if mode == "current":
        return display_windows_directory(shell_directory)
    position = arguments.index("resume") + 1
    if position >= len(arguments) or not SESSION_UUID.fullmatch(arguments[position]) or not Path(home).is_absolute():
        return ""
    identifier = arguments[position].lower()
    databases = [(int(match[1]), db) for db in Path(home).glob("state_*.sqlite")
                 if (match := re.fullmatch(r"state_(\d+)\.sqlite", db.name))]
    for _, database in sorted(databases, reverse=True):
        try:
            with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=.1)) as connection:
                record = connection.execute("SELECT cwd FROM threads WHERE id = ?", (identifier,)).fetchone()
            if record and (directory := display_windows_directory(record[0])):
                return directory
        except sqlite3.Error:
            continue
    return ""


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
        self.post_message = bind(user, "PostMessageW", boolean, hwnd, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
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

    def request_close(self, hwnd):
        return bool(self.post_message(hwnd, 0x0010, 0, 0))  # WM_CLOSE

    def request_minimize(self, hwnd):
        return bool(self.show_window(hwnd, 7))  # SW_SHOWMINNOACTIVE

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
        self.drafts = set()
        self.reply_observer = None
        self.raw_foreground = None
        self.raw_foreground_since = 0.0
        self.last_active = None
        self.needs_write = False
        self.snapshot = []
        self.version = 0
        self.thread = None
        self.closed = False
        self.tab_cache = {}
        self.directory_cache = {}
        self.tab_checked = 0
        if self.desktop:
            try:
                saved = json.loads(registry.read_text("utf-8"))
                for row in saved:
                    if (isinstance(row, dict) and re.fullmatch(r"[0-9a-f]{32}", row.get("id", ""))
                            and isinstance(row.get("hwnd"), int) and isinstance(row.get("file"), str)
                            and isinstance(row.get("started"), int)):
                        if "arguments" not in row or "sessionId" in row or "sessionCwd" in row:
                            migrate_launch_arguments(row)
                            self.needs_write = True
                        self.managed[row["id"]] = row
            except (OSError, ValueError, TypeError):
                pass

    def start(self):
        with self.condition:
            if self.desktop and not self.thread and not self.closed:
                self.thread = threading.Thread(target=self.watch, daemon=True, name="agent-windows")
                self.thread.start()

    def launch(self, file, identifier, profile=None, restoring=False, state_token=None):
        with self.condition:
            previous = self.managed.get(identifier)
            if identifier in self.pending or (restoring and not (previous and previous.get("closed"))):
                return False
            handle = self.desktop.new_event(None, True, False, "Local\\" + window_marker(identifier))
            if not handle:
                raise ctypes.WinError(ctypes.get_last_error())
            row = {"id": identifier, "file": file, "started": time.time_ns() // 1_000_000,
                   "profile": profile, "stateToken": state_token or identifier, "arguments": ""}
            if restoring:
                row.update(alias=previous.get("alias", ""), started=previous["started"])
                for key in ("title", "cwd", "arguments", "argumentCwd", "emoji", "iconImage", "replyAt", "replySeenAt"):
                    if key in previous:
                        row[key] = previous[key]
            self.pending[identifier] = (row, time.monotonic() + 15, handle)
        self.start()
        return True

    def state_path(self, identifier):
        return self.registry.with_name(f".proxy-manager-window-{identifier}.json")

    def shell_state(self, identifier):
        path = self.state_path(identifier)
        try:
            if path.stat().st_size > 32768:
                return {}
            data = json.loads(path.read_text("utf-8-sig"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        value = data.get("cwd")
        if isinstance(value, str) and PureWindowsPath(value).is_absolute() and "\x00" not in value:
            return {"cwd": value}
        return {}

    def archived(self, identifier):
        with self.condition:
            row = self.managed.get(identifier)
            return row.copy() if row and row.get("closed") and identifier not in self.pending else None

    def record(self, identifier):
        with self.condition:
            row = self.managed.get(identifier)
            return row.copy() if row else None

    def displayed_directory(self, identifier):
        with self.condition:
            for row in self.snapshot:
                if row["id"] == identifier:
                    return row.get("agentCwd") or row.get("cwd")
        return None

    def save_arguments(self, identifier, value, profile):
        with self.condition:
            previous = self.managed.get(identifier)
            if not previous or identifier in self.pending:
                return False
            updated = dict(previous, arguments=value, profile=profile)
            if value != previous.get("arguments"):
                updated.pop("argumentCwd", None)
            self.write(self.registry, [updated if key == identifier else item for key, item in self.managed.items()])
            self.managed[identifier] = updated
            self.directory_cache.pop(identifier, None)
            self.publish([dict(item, arguments=value, agentCwd="", canEditArguments=True) if item["id"] == identifier else item
                          for item in self.snapshot])
            return True

    def forget(self, identifier):
        with self.condition:
            row = self.managed.get(identifier)
            if not row or identifier in self.pending:
                return False
            self.write(self.registry, [item for key, item in self.managed.items() if key != identifier])
            del self.managed[identifier]
            self.drafts.discard(identifier)
            self.directory_cache.pop(identifier, None)
            if self.last_active == identifier:
                self.last_active = None
            self.publish([item for item in self.snapshot if item["id"] != identifier])
            self.remove_checkpoint(row)
            return True

    def remove_checkpoint(self, row):
        token = row.get("stateToken")
        if isinstance(token, str) and re.fullmatch(r"[0-9a-f]{32}", token):
            try:
                self.state_path(token).unlink(missing_ok=True)
                self.state_path(token).with_suffix(".reply.json").unlink(missing_ok=True)
            except OSError:
                pass

    def close_window(self, identifier):
        with self.condition:
            row = self.managed.get(identifier)
            if not row or row.get("closed") or not self.desktop.owns(row["hwnd"], identifier):
                return None
            return self.desktop.request_close(row["hwnd"])

    def minimize_all(self):
        minimized = failed = 0
        pending = {}
        with self.condition:
            for identifier, row in self.managed.items():
                hwnd = row["hwnd"]
                if row.get("closed") or not self.desktop.owns(hwnd, identifier) or self.desktop.is_iconic(hwnd):
                    continue
                if self.desktop.request_minimize(hwnd):
                    pending[identifier] = hwnd
                else:
                    failed += 1

        # ShowWindowAsync queues the change. Give Terminal time to apply it before reporting the result.
        deadline = time.monotonic() + 0.5
        while pending:
            for identifier, hwnd in list(pending.items()):
                if not self.desktop.owns(hwnd, identifier):
                    del pending[identifier]
                elif self.desktop.is_iconic(hwnd):
                    del pending[identifier]
                    minimized += 1
            if not pending or time.monotonic() >= deadline:
                break
            time.sleep(0.025)
        return {"minimized": minimized, "failed": failed + len(pending)}

    def agent_directory(self, identifier, row, now):
        profile = row.get("profile")
        arguments = row.get("arguments")
        if not (profile and profile[0] == "codex" and profile[1] and arguments):
            return ""
        key = (profile[1], arguments, row.get("argumentCwd") or row.get("cwd", ""))
        cached = self.directory_cache.get(identifier)
        if cached and cached[0] == key and now < cached[1]:
            return cached[2]
        try:
            directory = codex_record_directory(*key)
        except (ValueError, OSError):
            directory = ""
        self.directory_cache[identifier] = (key, now + 5, directory)
        return directory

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

    def set_draft(self, identifier, present):
        with self.condition:
            if identifier not in self.managed:
                return
            if present:
                self.drafts.add(identifier)
            else:
                self.drafts.discard(identifier)
            self.publish([dict(row, draft=present) if row["id"] == identifier else row for row in self.snapshot])

    def clear_drafts(self):
        with self.condition:
            if self.drafts:
                self.drafts.clear()
                self.publish([dict(row, draft=False) for row in self.snapshot])

    def rename(self, identifier, alias, emoji=None, icon_image=None):
        with self.condition:
            row = self.managed.get(identifier)
            if not row or not (row.get("closed") or self.desktop.owns(row["hwnd"], identifier)):
                return False
            if icon_image:
                emoji = ""
            elif emoji:
                icon_image = ""
            changes = {"alias": alias}
            if emoji is not None:
                changes["emoji"] = emoji
            if icon_image is not None:
                changes["iconImage"] = icon_image
            if any(row.get(key, "") != value for key, value in changes.items()):
                updated = dict(row, **changes)
                self.write(self.registry, [updated if key == identifier else item for key, item in self.managed.items()])
                self.managed[identifier] = updated
                self.publish([dict(item, **changes) if item["id"] == identifier else item for item in self.snapshot])
            return True

    def focus(self, identifier, summon):
        with self.condition:
            row = self.managed.get(identifier)
        if not row or row.get("closed") or not self.desktop.owns(row["hwnd"], identifier):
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
            if hwnd and not row.get("closed") and row["hwnd"] == hwnd:
                self.last_active = identifier
                break

    def managed_foreground(self, hwnd):
        if hwnd:
            target = self.desktop.get_property(hwnd, COMPOSER_TARGET_PROPERTY)
            if target:
                for identifier, row in self.managed.items():
                    if row["hwnd"] == target and not row.get("closed") and self.desktop.owns(target, identifier):
                        return target
        return hwnd

    def composing(self, hwnd):
        editor = self.desktop.get_property(hwnd, COMPOSER_SELECTED_PROPERTY)
        return bool(editor and self.desktop.get_property(editor, COMPOSER_TARGET_PROPERTY) == hwnd)

    def read_reply(self, row):
        token = row.get("stateToken", row["id"])
        if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{32}", token):
            return 0
        path = self.state_path(token).with_suffix(".reply.json")
        try:
            if path.stat().st_size > 1024:
                return 0
            data = json.loads(path.read_text("utf-8"))
            at = data.get("at") if isinstance(data, dict) else None
            return at if type(at) is int and 0 < at <= time.time_ns() // 1_000_000 + 300_000 else 0
        except (OSError, ValueError):
            return 0

    def acknowledge_reply(self, identifier):
        with self.condition:
            row = self.managed.get(identifier)
            if row and row.get("replyAt", 0) > row.get("replySeenAt", 0):
                row["replySeenAt"] = row["replyAt"]
                self.needs_write = True
                self.publish([dict(item, unreadReply=False) if item["id"] == identifier else item for item in self.snapshot])

    def watch(self):
        receive, hooks = self.desktop.hooks(lambda hwnd: self.remember_foreground(self.managed_foreground(hwnd)))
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
        replies = []
        with self.condition:
            pending = list(self.pending)
            tracked = [row["hwnd"] for row in self.managed.values() if not row.get("closed")]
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
            dirty = False
            markers = {match[0]: hwnd for hwnd, title in titles.items()
                       if (match := re.search(r"ProxyDesk-Agent-[0-9a-f]{32}\b", title))}
            for identifier, (row, deadline, event) in list(self.pending.items()):
                hwnd = markers.get(window_marker(identifier))
                if hwnd and self.desktop.bind(hwnd, identifier):
                    self.managed[identifier] = dict(row, hwnd=hwnd)
                    dirty = True
                    self.desktop.set_event(event)
                    self.cancel(identifier)
                elif now >= deadline:
                    self.cancel(identifier)
                    self.remove_checkpoint(row)
            raw_foreground = self.desktop.active_window()
            if raw_foreground != self.raw_foreground:
                self.raw_foreground = raw_foreground
                self.raw_foreground_since = now
            foreground = self.managed_foreground(raw_foreground)
            self.remember_foreground(foreground)
            current = []
            for identifier, row in list(self.managed.items()):
                hwnd = row["hwnd"]
                if not row.get("closed"):
                    token = row.get("stateToken", identifier)
                    updates = self.shell_state(token) if isinstance(token, str) and re.fullmatch(r"[0-9a-f]{32}", token) else {}
                    reply_at = self.read_reply(row)
                    if reply_at > row.get("replyAt", 0):
                        updates["replyAt"] = reply_at
                        if raw_foreground != hwnd or self.composing(hwnd):
                            replies.append(identifier)
                    latest_reply = max(reply_at, row.get("replyAt", 0))
                    if (raw_foreground == hwnd and now - self.raw_foreground_since >= 0.6 and not self.composing(hwnd)
                            and latest_reply > row.get("replySeenAt", 0)):
                        updates["replySeenAt"] = latest_reply
                    if self.desktop.owns(hwnd, identifier):
                        title = titles.get(hwnd, "")
                        if title and window_marker(identifier) not in title:
                            updates["title"] = title
                    else:
                        updates.update(closed=True, hwnd=0)
                        if self.last_active == identifier:
                            self.last_active = None
                    if any(row.get(key) != value for key, value in updates.items()):
                        row.update(updates)
                        dirty = True
                title = row.get("title") or row["file"].replace("\\", "/").rsplit("/", 1)[-1]
                closed = bool(row.get("closed"))
                current.append({key: row[key] for key in ("id", "file", "started")} | {
                    "title": title, "alias": row.get("alias", ""), "emoji": row.get("emoji", ""),
                    "iconImage": row.get("iconImage", ""),
                    "foreground": not closed and hwnd == foreground, "lastActive": identifier == self.last_active,
                    "composing": not closed and self.composing(hwnd),
                    "draft": identifier in self.drafts,
                    "replyAt": row.get("replyAt", 0),
                    "unreadReply": row.get("replyAt", 0) > row.get("replySeenAt", 0),
                    "closed": closed, "cwd": row.get("cwd", ""), "agentCwd": self.agent_directory(identifier, row, now),
                    "arguments": row.get("arguments", ""),
                    "canEditArguments": bool(row.get("profile") and row["profile"][0] in WINDOW_ARGUMENT_AGENTS),
                })
            if self.last_active not in self.managed:
                self.last_active = None
            current.sort(key=lambda row: (row["started"], row["id"]), reverse=True)
            self.needs_write = self.needs_write or dirty
            if self.needs_write:
                try:
                    self.write(self.registry, list(self.managed.values()))
                except OSError:
                    pass  # The in-memory list remains available if the workspace is read-only.
                else:
                    self.needs_write = False
                    for row in self.managed.values():
                        if row.get("closed"):
                            self.remove_checkpoint(row)
            self.publish(current)
        if self.reply_observer:
            for identifier in replies:
                self.reply_observer(identifier)
