"""Track Windows Terminal windows created by Agent launchers."""
from __future__ import annotations

from contextlib import closing
import base64
import ctypes
from ctypes import wintypes
import hashlib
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
REPLY_GRACE_MS = 30_000
SPINNER_FRAME = re.compile(r"(?<![\u2800-\u28ff])[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏](?![\u2800-\u28ff])")


# Only explicit window status phrases count. A slow operation is not an approval request.
APPROVAL_TITLE = re.compile(
    r"^\s*(?:\[\s*[!.]\s*\]\s*)?action required(?=\s*(?:$|[|·:：—–]| - ))|"
    r"(?:^|[|·:：—–]| - )\s*(?:[⚠⏸✋]\ufe0f?\s*)?"
    r"(?:waiting for (?:your )?(?:approval|confirmation|permission)|"
    r"(?:approval|permission|confirmation) (?:required|needed)|"
    r"needs (?:your )?(?:approval|permission|confirmation)|等待(?:用户)?(?:确认|授权|审批)|需要(?:用户)?(?:确认|授权|审批)|待确认)"
    r"(?=\s*(?:$|[|·:：—–]| - ))", re.I
)


def window_work(row, title, reply_at, now):
    """Keep task completion independent of focus and automatic chat read receipts."""
    work = row.get("work") or {}
    phase = work.get("state")
    if reply_at > row.get("replyAt", 0) and reply_at >= work.get("at", 0):
        # A previous turn can finish while another prompt is already queued.
        # In that case wait for a match to the latest submission.
        if not work.get("overlap"):
            return {"state": "done", "at": reply_at}
    if not title and not phase:
        return work
    previous = row.get("title", "")
    current = title or previous
    busy = bool(SPINNER_FRAME.search(current))
    waiting = bool(APPROVAL_TITLE.search(current))
    if phase in (None, "done"):
        if waiting and ("work" not in row or not APPROVAL_TITLE.search(previous)):
            return {"state": "attention", "at": now}
        if busy and ("work" not in row or not SPINNER_FRAME.search(previous)):
            return {"state": "working", "at": now}
        return work
    if waiting:
        return dict(work, state="attention")
    if busy or phase == "attention":
        if phase == "unknown":
            if SPINNER_FRAME.search(previous):
                return work
            if work.get("message"):
                return dict(work, state="working", quiet=0)
            return {"state": "working", "at": now}
        return dict(work, state="working", quiet=0)
    quiet = work.get("quiet")
    codex_title = not work.get("message") and row.get("profile") and row["profile"][0] == "codex"
    if codex_title and quiet and now - quiet > 8000 and title:
        # A title animation alone is temporary activity. A fresh quiet title
        # also clears persisted warnings from this case after a restart.
        if not session_id(row.get("replySession")) and not resume_id("codex", row.get("arguments", "")):
            return {}
    if phase == "working":
        if SPINNER_FRAME.search(previous):
            return dict(work, quiet=now)
        # A long turn can end with the transcript still being flushed. Measure
        # that delay from the spinner stopping, not from the original send.
        grace = REPLY_GRACE_MS if work.get("matched") or codex_title else 8000
        if quiet and now - quiet > grace:
            return dict(work, state="unknown")
        if not quiet and not work.get("matched") and now - work["at"] > 180_000:
            return dict(work, state="unknown")
    return work


def stable_window_title(title):
    # Keep the busy indicator, but let the browser animate its ten frames.
    if APPROVAL_TITLE.search(title):
        title = re.sub(r"^\[\s*\.\s*\](?=\s*action required\b)", "[ ! ]", title, flags=re.I)
    return SPINNER_FRAME.sub("⠋", title)


@lru_cache(maxsize=128)
def icon_key(image):
    return hashlib.sha256(image.encode("ascii")).hexdigest() if image else ""


class WindowStream:
    """Connection-local state. A reconnect always starts with a complete snapshot."""
    def __init__(self):
        self.previous = None
        self.icons = set()

    def update(self, rows):
        previous = self.previous or {}
        current = {row["id"]: row for row in rows}
        event = {"reset": self.previous is None, "updates": [], "removed": list(previous.keys() - current.keys()),
                 "icons": {}}
        for identifier, row in current.items():
            if row == previous.get(identifier):
                continue
            old = previous.get(identifier, {})
            item = {k: v for k, v in row.items() if k not in old or old[k] != v}
            item["id"] = identifier
            if "iconImage" in item:
                image = item.pop("iconImage")
                key = icon_key(image) if image and valid_window_icon(image) else ""
                item["iconKey"] = key
                if key and key not in self.icons:
                    event["icons"][key] = image
                    self.icons.add(key)
            event["updates"].append(item)
        self.previous = current
        return event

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


def session_id(value):
    return value.lower() if isinstance(value, str) and SESSION_UUID.fullmatch(value) else ""


def resume_id(agent, arguments):
    try:
        args = parse_launch_arguments(arguments)
    except (ValueError, OSError):
        return ""
    flags = ("resume",) if agent == "codex" else ("resume", "--resume", "-r")
    for i, arg in enumerate(args):
        if arg == "--":
            break
        if arg in flags and i + 1 < len(args):
            return session_id(args[i + 1])
        if arg.startswith("--resume=") and agent != "codex":
            return session_id(arg.partition("=")[2])
    return ""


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

        # Only foreground changes need a desktop-wide hook. In particular, global
        # NAMECHANGE fires for every unrelated control and terminal spinner frame.
        hooks = [self.set_hook(0x0003, 0x0003, None, receive, 0, 0, 0)]
        return receive, hooks

    def destruction_hooks(self, handles, receive, installed):
        pids = set()
        for hwnd in handles:
            pid = wintypes.DWORD()
            if self.window_process(hwnd, ctypes.byref(pid)) and pid.value:
                pids.add(pid.value)
        for pid in installed.keys() - pids:
            self.unhook(installed.pop(pid))
        for pid in pids - installed.keys():
            hook = self.set_hook(0x8001, 0x8001, None, receive, pid, 0, 0)
            if hook:
                installed[pid] = hook

    def wake(self, thread_id):
        ctypes.windll.user32.PostThreadMessageW(thread_id, 0, 0, 0)  # WM_NULL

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
        self.delivering = set()
        self.message_counts = {}
        self.reply_observer = None
        self.history_observer = None
        self.terminal_observer = None
        self.history_versions = {}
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
        self.file_cache = {}
        self.icon_folder = registry.parent / "data" / "window-icons"
        self.saved_icons = set()
        self.title_deadline = None
        self.title_limit = None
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
                        key = row.pop("iconKey", "")
                        if isinstance(key, str) and re.fullmatch(r"[0-9a-f]{64}", key):
                            try:
                                image = json.loads((self.icon_folder / (key + ".json")).read_text("utf-8"))
                                if valid_window_icon(image) and icon_key(image) == key:
                                    row["iconImage"] = image
                                    self.saved_icons.add(key)
                            except (ValueError, OSError):
                                pass
                            if not row.get("iconImage"):
                                row["iconKey"] = key  # Keep the reference if storage is temporarily unavailable.
                        elif row.get("iconImage") and valid_window_icon(row["iconImage"]):
                            self.needs_write = True
                        work = row.get("work")
                        if work and (not isinstance(work, dict) or
                                     work.get("state") not in ("working", "done", "unknown", "attention") or
                                     type(work.get("at")) is not int or
                                     any(type(work.get(k, 0)) is not int for k in ("message", "quiet"))):
                            row.pop("work", None)
                        self.managed[row["id"]] = row
            except (OSError, ValueError, TypeError):
                pass

    def save_registry(self, rows):
        records = []
        for original in rows:
            row = original.copy()
            image = row.pop("iconImage", "")
            if image and valid_window_icon(image):
                key = icon_key(image)
                if key not in self.saved_icons:
                    self.icon_folder.mkdir(parents=True, exist_ok=True)
                    self.write(self.icon_folder / (key + ".json"), image)
                    self.saved_icons.add(key)
                row["iconKey"] = key
            records.append(row)
        # Commit references only after all required icons are durable.
        self.write(self.registry, records)
        self.title_deadline = self.title_limit = None
        self.needs_write = False

    def wake(self):
        if self.thread and self.thread.native_id:
            self.desktop.wake(self.thread.native_id)

    def start(self):
        with self.condition:
            if self.desktop and not self.thread and not self.closed:
                self.thread = threading.Thread(target=self.watch, daemon=True, name="agent-windows")
                self.thread.start()

    def launch(self, file, identifier, profile=None, restoring=False, state_token=None, cwd="", identity=None):
        with self.condition:
            previous = self.managed.get(identifier)
            if identifier in self.pending or (restoring and not (previous and previous.get("closed")
                                                                  and not previous.get("embeddedId"))):
                return False
            handle = self.desktop.new_event(None, True, False, "Local\\" + window_marker(identifier))
            if not handle:
                raise ctypes.WinError(ctypes.get_last_error())
            row = {"id": identifier, "file": file, "started": time.time_ns() // 1_000_000,
                   "profile": profile, "stateToken": state_token or identifier, "arguments": ""}
            if cwd:
                row["cwd"] = cwd
            if identity and not restoring:
                row.update({k:identity[k] for k in ("alias", "emoji", "iconImage") if identity.get(k)})
            if restoring:
                row.update(alias=previous.get("alias", ""), started=previous["started"])
                for key in ("title", "cwd", "arguments", "argumentCwd", "emoji", "iconImage", "replyAt", "replySeenAt", "legacyBrowser"):
                    if key in previous:
                        row[key] = previous[key]
            self.pending[identifier] = (row, time.monotonic() + 15, handle)
        self.start()
        self.wake()
        return True

    def state_path(self, identifier):
        return self.registry.with_name(f".proxy-manager-window-{identifier}.json")

    def checkpoint(self, path, limit):
        try:
            stat = path.stat()
            if stat.st_size > limit:
                return {}
            signature = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
            cached = self.file_cache.get(path)
            if cached and cached[0] == signature:
                return cached[1]
            data = json.loads(path.read_text("utf-8-sig"))
        except (OSError, ValueError):
            self.file_cache.pop(path, None)
            return {}
        if not isinstance(data, dict):
            return {}
        self.file_cache[path] = (signature, data)
        return data

    def shell_state(self, identifier):
        data = self.checkpoint(self.state_path(identifier), 32768)
        value = data.get("cwd")
        if isinstance(value, str) and PureWindowsPath(value).is_absolute() and "\x00" not in value:
            return {"cwd": value}
        return {}

    def archived(self, identifier):
        with self.condition:
            row = self.managed.get(identifier)
            return row.copy() if row and row.get("closed") and not row.get("embeddedId") and identifier not in self.pending else None

    def attach_terminal(self, session, identifier, profile):
        # Record identity survives switching hosts. A PTY process and its
        # checkpoint have their own temporary ID, never a native window handle.
        with self.condition:
            previous = self.managed.get(identifier)
            if identifier in self.pending or (previous and not previous.get("closed")):
                raise ValueError("Window already active")
            row = dict(previous or {}, id=identifier, file=session["file"], hwnd=0, closed=True,
                       embeddedId=session["id"], profile=profile)
            row.setdefault("arguments", "")
            row.setdefault("started", session["started"])
            row.setdefault("title", session["title"])
            if not previous:
                row.update({k:session[k] for k in ("alias", "emoji", "iconImage") if session.get(k)})
                if session.get("startAgent"):
                    row.update(startAgent=True, arguments=session.get("arguments", ""))
                    if row["arguments"]:
                        row["argumentCwd"] = session.get("cwd", "")
            if session.get("cwd"):
                row["cwd"] = session["cwd"]
            self.save_registry((self.managed | {identifier:row}).values())
            self.managed[identifier] = row
            self.publish([item for item in self.snapshot if item["id"] != identifier])
            self.terminal_fields(session, row)

    def terminal_fields(self, session, row):
        cwd = session.get("cwd") or row.get("cwd", "")
        if "embeddedStarted" not in row and type(session.get("started")) is int and session["started"] > 0:
            row["embeddedStarted"] = session["started"]
            profile = row.get("profile")
            row["embeddedSession"] = resume_id(profile[0], row.get("arguments", "")) if profile else ""
            self.needs_write = True
            if self.history_observer:
                self.history_observer(row["id"])
        # A live PTY can still report the launcher it used before migration.
        session.update(recordId=row["id"], file=row["file"], cwd=cwd, arguments=row.get("arguments", ""),
                       messageCount=self.message_counts.get(row["id"], 0),
                       historyVersion=self.history_versions.get(row["id"], 0),
                       canEditArguments=bool(row.get("profile") and row["profile"][0] in WINDOW_ARGUMENT_AGENTS),
                       agentCwd=self.agent_directory(row["id"], dict(row, cwd=cwd), time.monotonic()))

    def attached_terminals(self):
        with self.condition:
            return {row["embeddedId"] for row in self.managed.values() if row.get("embeddedId")}

    def sync_terminals(self, sessions, *, closing=None, reconcile=()):
        with self.condition:
            live = {s["id"]:s for s in sessions}
            dirty = False
            for row in self.managed.values():
                runtime = row.get("embeddedId")
                if not runtime:
                    continue
                session = live.get(runtime)
                if session:
                    cwd = session.get("cwd")
                    if cwd and row.get("cwd") != cwd:
                        row["cwd"] = cwd
                        dirty = True
                    self.terminal_fields(session, row)
                # Only release IDs that were already attached before the poll.
                if runtime == closing or (runtime in reconcile and not session) or (session and session.get("exit") == 0):
                    if self.terminal_observer:
                        self.terminal_observer(row.copy())
                    row.pop("embeddedStarted", None)
                    row.pop("embeddedSession", None)
                    row.pop("embeddedId", None)
                    if session and session.get("title"):
                        row["title"] = session["title"]
                    dirty = True
            if dirty:
                self.needs_write = True
                self.wake()

    def record(self, identifier):
        with self.condition:
            row = self.managed.get(identifier)
            return row.copy() if row else None

    def displayed_directory(self, identifier):
        with self.condition:
            record = self.managed.get(identifier)
            if record and record.get("embeddedId"):
                return self.agent_directory(identifier, record, time.monotonic()) or record.get("cwd")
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
            self.save_registry([updated if key == identifier else item for key, item in self.managed.items()])
            self.managed[identifier] = updated
            self.directory_cache.pop(identifier, None)
            self.publish([dict(item, arguments=value, agentCwd="", canEditArguments=True) if item["id"] == identifier else item
                          for item in self.snapshot])
            return True

    def forget(self, identifier):
        with self.condition:
            row = self.managed.get(identifier)
            if not row or row.get("embeddedId") or identifier in self.pending:
                return False
            self.save_registry([item for key, item in self.managed.items() if key != identifier])
            del self.managed[identifier]
            self.drafts.discard(identifier)
            self.history_versions.pop(identifier, None)
            self.directory_cache.pop(identifier, None)
            if self.last_active == identifier:
                self.last_active = None
            self.publish([item for item in self.snapshot if item["id"] != identifier])
            self.remove_checkpoint(row)
            return True

    def remove_checkpoint(self, row):
        token = row.get("stateToken")
        if isinstance(token, str) and re.fullmatch(r"[0-9a-f]{32}", token):
            self.file_cache.pop(self.state_path(token), None)
            self.file_cache.pop(self.state_path(token).with_suffix(".reply.json"), None)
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

    def delivery_busy(self, identifier):
        with self.condition:
            return identifier in self.delivering

    def set_delivery(self, identifier, active):
        """Reserve a single WT across the native and web composers."""
        with self.condition:
            if active:
                if identifier in self.delivering:
                    return False
                self.delivering.add(identifier)
            else:
                self.delivering.discard(identifier)
            self.publish([dict(row, delivering=active) if row["id"] == identifier else row for row in self.snapshot])
            return True

    def clear_drafts(self):
        self.restore_drafts(set())

    def restore_drafts(self, identifiers):
        with self.condition:
            self.drafts = self.managed.keys() & identifiers
            self.publish([dict(row, draft=row["id"] in self.drafts) for row in self.snapshot])

    def update_message_counts(self, counts):
        with self.condition:
            self.message_counts = counts
            self.publish([dict(row, messageCount=counts.get(row["id"], 0)) for row in self.snapshot])

    def history_changed(self, identifier):
        with self.condition:
            version = self.history_versions.get(identifier, 0) + 1
            self.history_versions[identifier] = version
            self.publish([dict(item, historyVersion=version) if item["id"] == identifier else item
                          for item in self.snapshot])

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
                if icon_image is not None:
                    updated.pop("iconKey", None)
                self.save_registry([updated if key == identifier else item for key, item in self.managed.items()])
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
            if self.title_deadline or self.needs_write:
                try:
                    self.save_registry(self.managed.values())
                except OSError:
                    pass
            self.condition.notify_all()
            self.wake()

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
            return 0, ""
        path = self.state_path(token).with_suffix(".reply.json")
        event = self.checkpoint(path, 1024)
        at = event.get("at")
        if type(at) is not int or not 0 < at <= time.time_ns() // 1_000_000 + 300_000:
            return 0, ""
        session = event.get("session")
        if (row.get("profile") and row["profile"][0] == event.get("agent")
                and isinstance(session, str) and SESSION_UUID.fullmatch(session)):
            return at, session.lower()
        return at, ""

    @staticmethod
    def work_fields(row):
        work = {} if row.get("closed") else row.get("work") or {}
        return {"workState": work.get("state", ""), "workAt": work.get("at", 0),
                "workMatched": work.get("state") == "working" and bool(work.get("matched"))}

    def set_work(self, row, work):
        # Caller holds condition. Do not send message IDs, prompts or session IDs to the browser.
        if row.get("work") == work:
            return
        row["work"] = work
        self.needs_write = True
        self.publish([dict(item, **self.work_fields(row)) if item["id"] == row["id"] else item
                      for item in self.snapshot])
        self.wake()

    def submitted(self, identifier, hwnd, mid, status, started):
        with self.condition:
            row = self.managed.get(identifier)
            if (not row or row.get("closed") or row["hwnd"] != hwnd or
                    status not in ("sent", "uncertain", "failed") or not row.get("profile")):
                return
            previous = row.get("work") or {}
            if previous.get("message", 0) >= mid:
                return
            if status == "failed" and previous.get("state") in ("working", "attention"):
                return
            if previous.get("state") == "done" and previous["at"] >= started:
                return
            work = {"state": "working" if status == "sent" else "unknown", "at": started, "message": mid}
            if previous.get("message") and previous.get("state") in ("working", "attention"):
                work["overlap"] = True
            self.set_work(row, work)

    def message_progress(self, identifier, mid, phase):
        with self.condition:
            row = self.managed.get(identifier)
            if not row or row.get("closed"):
                return
            work = row.get("work") or {}
            if work.get("message") != mid:
                return
            if phase == "done":
                self.set_work(row, {"state": "done", "at": time.time_ns() // 1_000_000})
            elif phase == "cancelled":
                self.set_work(row, {})
            elif phase == "aborted":
                self.set_work(row, dict(work, state="unknown", matched=True))
            elif phase == "waiting" and not work.get("matched"):
                self.set_work(row, dict(work, state="working", matched=True))

    def terminal_result(self, identifier, original, state):
        with self.condition:
            row = self.managed.get(identifier)
            if (not row or row.get("closed") or any(row.get(k) != original.get(k)
                    for k in ("work", "stateToken", "profile", "replySession", "arguments"))):
                return
            self.set_work(row, {} if state == "idle" else {"state": state, "at": time.time_ns() // 1_000_000})

    def acknowledge_work(self, identifier, at):
        with self.condition:
            row = self.managed.get(identifier)
            work = (row or {}).get("work") or {}
            if work.get("state") == "done" and work["at"] == at:
                self.set_work(row, {})

    def acknowledge_reply(self, identifier):
        with self.condition:
            row = self.managed.get(identifier)
            if row and row.get("replyAt", 0) > row.get("replySeenAt", 0):
                row["replySeenAt"] = row["replyAt"]
                self.needs_write = True
                self.publish([dict(item, unreadReply=False) if item["id"] == identifier else item for item in self.snapshot])

    def watch(self):
        def foreground(hwnd):
            with self.condition:
                self.remember_foreground(self.managed_foreground(hwnd))
        receive, hooks = self.desktop.hooks(foreground)
        destroyed = {}
        tracked = None
        try:
            while not self.closed:
                self.scan()
                with self.condition:
                    handles = tuple(r["hwnd"] for r in self.managed.values() if not r.get("closed"))
                    interval = 150 if self.pending else 750 if handles or self.needs_write else 5000
                if handles != tracked:
                    self.desktop.destruction_hooks(handles, receive, destroyed)
                    tracked = handles
                # Coalesce short bursts of native events into a single scan.
                earliest = time.monotonic() + .04
                self.desktop.wait(interval)
                while not self.closed and time.monotonic() < earliest:
                    self.desktop.wait(max(1, int((earliest - time.monotonic()) * 1000)))
        finally:
            for hook in filter(None, [*hooks, *destroyed.values()]):
                self.desktop.unhook(hook)
            for identifier in list(self.pending):
                self.cancel(identifier)

    def scan(self):
        replies = []
        histories = []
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
            wall_ms = time.time_ns() // 1_000_000
            self.remember_foreground(foreground)
            current = []
            for identifier, row in list(self.managed.items()):
                if row.get("embeddedId"):
                    continue
                hwnd = row["hwnd"]
                if not row.get("closed"):
                    token = row.get("stateToken", identifier)
                    updates = self.shell_state(token) if isinstance(token, str) and re.fullmatch(r"[0-9a-f]{32}", token) else {}
                    reply_at, session = self.read_reply(row)
                    if reply_at > row.get("replyAt", 0):
                        updates["replyAt"] = reply_at
                        updates["replySession"] = session
                        histories.append(identifier)
                        if raw_foreground != hwnd or self.composing(hwnd):
                            replies.append(identifier)
                    latest_reply = max(reply_at, row.get("replyAt", 0))
                    if (raw_foreground == hwnd and now - self.raw_foreground_since >= 0.6 and not self.composing(hwnd)
                            and latest_reply > row.get("replySeenAt", 0)):
                        updates["replySeenAt"] = latest_reply
                    if self.desktop.owns(hwnd, identifier):
                        title = titles.get(hwnd, "")
                        if title and window_marker(identifier) not in title:
                            updates["title"] = stable_window_title(title)
                        if row.get("profile"):
                            work = window_work(row, updates.get("title"), reply_at, wall_ms)
                            if work != (row.get("work") or {}):
                                updates["work"] = work
                                if work.get("quiet") and not row.get("work", {}).get("quiet"):
                                    histories.append(identifier)
                    else:
                        updates.update(closed=True, hwnd=0, work={})
                        if identifier not in histories:
                            histories.append(identifier)
                        if self.last_active == identifier:
                            self.last_active = None
                    changed = {key for key, value in updates.items() if row.get(key) != value}
                    if changed:
                        row.update(updates)
                        if changed == {"title"}:
                            self.title_limit = self.title_limit or now + 30
                            self.title_deadline = min(now + 1.5, self.title_limit)
                        else:
                            dirty = True
                title = row.get("title") or row["file"].replace("\\", "/").rsplit("/", 1)[-1]
                closed = bool(row.get("closed"))
                current.append({key: row[key] for key in ("id", "file", "started")} | {
                    "title": title, "alias": row.get("alias", ""), "emoji": row.get("emoji", ""),
                    "iconImage": row.get("iconImage", ""),
                    "foreground": not closed and hwnd == foreground, "lastActive": identifier == self.last_active,
                    "composing": not closed and self.composing(hwnd),
                    "delivering": identifier in self.delivering,
                    "agent": row["profile"][0] if row.get("profile") else "",
                    **self.work_fields(row),
                    "draft": identifier in self.drafts,
                    "messageCount": self.message_counts.get(identifier, 0),
                    "historyVersion": self.history_versions.get(identifier, 0),
                    "replyAt": row.get("replyAt", 0),
                    "unreadReply": row.get("replyAt", 0) > row.get("replySeenAt", 0),
                    "closed": closed, "cwd": row.get("cwd", ""), "agentCwd": self.agent_directory(identifier, row, now),
                    "arguments": row.get("arguments", ""),
                    "canEditArguments": bool(row.get("profile") and row["profile"][0] in WINDOW_ARGUMENT_AGENTS),
                })
            if self.last_active not in self.managed:
                self.last_active = None
            current.sort(key=lambda row: (row["started"], row["id"]), reverse=True)
            self.needs_write = self.needs_write or dirty or bool(self.title_deadline and now >= self.title_deadline)
            if self.needs_write:
                try:
                    self.save_registry(self.managed.values())
                except OSError:
                    pass  # The in-memory list remains available if the workspace is read-only.
                else:
                    self.needs_write = False
                    for row in self.managed.values():
                        if row.get("closed"):
                            self.remove_checkpoint(row)
            self.publish(current)
        if self.history_observer:
            for identifier in histories:
                self.history_observer(identifier)
        if self.reply_observer:
            for identifier in replies:
                self.reply_observer(identifier)
