"""Background delivery to one verified, workbench-owned Windows Terminal console.

Console attachment is process-wide. Only the short-lived child process attaches.
The parent pins the target before spawning it. No user input goes on a command line.
"""

import ctypes as ct
from ctypes import wintypes as w
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from agent_windows import APPROVAL_TITLE, WindowsDesktop

if os.name == "nt":
    from workbench_network import bind, close, kernel, open_process, process_index, times


EXECUTABLES = {"codex": "codex.exe", "claude": "claude.exe", "antigravity": "agy.exe"}
WRAPPERS = {"node.exe", "cmd.exe"}
ENTER_DELAY = .65
PROMPT_HINT = re.compile(
    r"^\s*(?:[│┃>❯›]\s*)?(?:enter (?:to )?(?:confirm|select|approve)|"
    r"(?:press |按)?(?:enter|回车)(?:键)?(?:以|可)?(?:确认|同意|选择)|"
    r"select (?:a )?login method|do you trust (?:the files in )?this folder|"
    r"\d+[.)]\s*(?:yes|allow|approve|允许|同意)|allow (?:once|always)|"
    r"yes, (?:proceed|allow once|i trust this folder))\b", re.I | re.M)


def background_agent(row):
    profile = row.get("profile")
    return profile[0] if profile and profile[0] in EXECUTABLES else None


def valid_submission(text):
    return (isinstance(text, str) and bool(text.strip()) and len(text) <= 4000
            and not any(ord(c) < 32 and c != "\n" or ord(c) == 127 or 0xd800 <= ord(c) <= 0xdfff for c in text))


def agent_chain(programs, shell, agent):
    """Allow npm/cmd shims, never a nested agent launched by an unrelated tool."""
    if programs.get(shell, {}).get("Name", "").lower() not in ("powershell.exe", "pwsh.exe"):
        return None
    found = []
    for pid, info in programs.items():
        if info["Name"].lower() not in EXECUTABLES.values():
            continue
        chain = [pid]
        parent = info["ParentProcessId"]
        while (parent in programs and parent not in chain and
               programs[parent]["Name"].lower() in WRAPPERS):
            chain.append(parent)
            parent = programs[parent]["ParentProcessId"]
        if parent == shell:
            if info["Name"].lower() != EXECUTABLES[agent]:
                return None
            found.append([*chain, shell])
    return found[0] if len(found) == 1 else None


def process_stamp(pid):
    handle = open_process(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        raise OSError("Process unavailable")
    try:
        stamps = [ct.c_ulonglong() for _ in range(4)]
        if not times(handle, *(ct.byref(stamp) for stamp in stamps)) or stamps[1].value:
            raise OSError("Process exited")
        return stamps[0].value
    finally:
        close(handle)


def console_owner(desktop, hwnd):
    """Require a single console owned by this exact WT, including while minimized."""
    owner = bind(ct.WinDLL("user32"), "GetWindow", w.HWND, w.HWND, w.UINT)
    matches = []
    name = ct.create_unicode_buffer(80)

    @desktop.enum_proc
    def collect(window, _):
        if (owner(window, 4) == hwnd and desktop.get_class(window, name, len(name))
                and name.value == "PseudoConsoleWindow"):
            pid = w.DWORD()
            if desktop.window_process(window, ct.byref(pid)):
                matches.append((window, pid.value))
        return True

    if not desktop.enumerate(collect, 0) or len(matches) != 1:
        raise OSError("Missing or ambiguous WT pane")
    return matches[0]


def identify(desktop, hwnd, identifier, agent):
    if not (desktop.terminal(hwnd) and desktop.owns(hwnd, identifier)):
        raise OSError("Window changed")
    if APPROVAL_TITLE.search(desktop.title(hwnd)):
        raise OSError("Confirmation pending")
    console, shell = console_owner(desktop, hwnd)
    chain = agent_chain(process_index(), shell, agent)
    if not chain:
        raise OSError("No unique matching Agent")
    return {"console": console, "chain": [[pid, process_stamp(pid)] for pid in chain]}


class Key(ct.Structure):
    _fields_ = [("down", w.BOOL), ("count", w.WORD), ("vk", w.WORD), ("scan", w.WORD),
                ("char", w.WORD), ("ctrl", w.DWORD)]


class InputRecord(ct.Structure):
    _fields_ = [("kind", w.WORD), ("key", Key)]


class ScreenInfo(ct.Structure):
    _fields_ = [("size", w._COORD), ("cursor", w._COORD), ("attributes", w.WORD),
                ("visible", w.SMALL_RECT), ("maximum", w._COORD)]


def paste_events(text):
    # Bracketed paste keeps embedded newlines inside one TUI message.
    raw = ("\x1b[200~" + text.replace("\n", "\r") + "\x1b[201~").encode("utf-16-le")
    return [InputRecord(1, Key(1, 1, 0, 0, unit, 0))
            for unit in (ct.c_ushort * (len(raw) // 2)).from_buffer_copy(raw)]


def enter_events():
    return [InputRecord(1, Key(down, 1, 13, 28, 13, 0)) for down in (1, 0)]


class Console:
    def __init__(self, job):
        self.job = job
        self.desktop = WindowsDesktop()
        self.handle = None
        self.output = None
        self.window = bind(kernel, "GetConsoleWindow", w.HWND)
        self.members = bind(kernel, "GetConsoleProcessList", w.DWORD, w.LPDWORD, w.DWORD)
        self.get_mode = bind(kernel, "GetConsoleMode", w.BOOL, w.HANDLE, w.LPDWORD)
        self.screen_info = bind(kernel, "GetConsoleScreenBufferInfo", w.BOOL, w.HANDLE, ct.POINTER(ScreenInfo))
        self.read_screen = bind(kernel, "ReadConsoleOutputCharacterW", w.BOOL, w.HANDLE, w.LPWSTR, w.DWORD,
                                w._COORD, w.LPDWORD)
        self.write_input = bind(kernel, "WriteConsoleInputW", w.BOOL, w.HANDLE, ct.POINTER(InputRecord),
                                w.DWORD, w.LPDWORD)

    def attach(self):
        shell = self.job["pin"]["chain"][-1][0]
        kernel.FreeConsole()  # CREATE_NO_WINDOW can still supply an invisible console.
        if not bind(kernel, "AttachConsole", w.BOOL, w.DWORD)(shell):
            raise OSError("Cannot attach")
        open_console = bind(kernel, "CreateFileW", w.HANDLE, w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID,
                            w.DWORD, w.DWORD, w.HANDLE)
        self.handle = open_console("CONIN$", 0xc0000000, 3, None, 3, 0, None)
        self.output = open_console("CONOUT$", 0x80000000, 3, None, 3, 0, None)
        if w.HANDLE(-1).value in (self.handle, self.output):
            raise OSError("Cannot access console")

    def prompt_clear(self):
        # Some approval menus don't change the title. Check the visible footer
        # locally only. Never send screen contents to the parent or logs.
        info = ScreenInfo()
        if not self.screen_info(self.output, ct.byref(info)):
            return False
        width = info.size.X
        bottom = info.visible.Bottom
        first = max(info.visible.Top, bottom - 15)
        length = width * (bottom - first + 1)
        if not 0 < length <= 32768:
            return False
        buf = ct.create_unicode_buffer(length)
        count = w.DWORD()
        if (not self.read_screen(self.output, buf, length, w._COORD(0, first), ct.byref(count))
                or not count.value):
            return False
        # Full-width characters use two cells. Read by row if cells and
        # characters differ so that menu entries still start on a new line.
        if count.value == length:
            lines = "\n".join(buf[i:i+width].rstrip() for i in range(0, length, width))
        else:
            rows = []
            for y in range(first, bottom + 1):
                if not self.read_screen(self.output, buf, width, w._COORD(0, y), ct.byref(count)):
                    return False
                rows.append(buf[:count.value].rstrip())
            lines = "\n".join(rows)
        return not PROMPT_HINT.search(lines)

    def check(self):
        job = self.job
        pin = identify(self.desktop, job["hwnd"], job["id"], job["agent"])
        if pin != job["pin"] or self.window() != pin["console"] or not self.prompt_clear():
            return False
        clients = (w.DWORD * 256)()
        total = self.members(clients, len(clients))
        if not 0 < total <= len(clients):
            return False
        active = set(clients[:total])
        mode = w.DWORD()
        # Never submit into an ordinary line-buffered/echoing shell.
        return (all(pid in active for pid, _ in pin["chain"])
                and self.get_mode(self.handle, ct.byref(mode)) and not mode.value & 6)

    def write(self, events):
        records = (InputRecord * len(events))(*events)
        count = w.DWORD()
        return (self.write_input(self.handle, records, len(records), ct.byref(count))
                and count.value == len(records))

    def close(self):
        for handle in (self.handle, self.output):
            if handle and handle != w.HANDLE(-1).value:
                close(handle)
        kernel.FreeConsole()


def submit(console, text):
    status = "failed"
    try:
        console.attach()
        events = paste_events(text)
        if not console.check():
            return "failed"
        # After the first attempted write even a partial failure must not be retried.
        status = "uncertain"
        if not console.write(events):
            return status
        time.sleep(ENTER_DELAY)
        if console.check() and console.write(enter_events()):
            return "sent"
    except OSError:
        pass
    finally:
        console.close()
    return status


def deliver(desktop, row, text):
    agent = background_agent(row)
    if not agent or not valid_submission(text) or (row.get("work") or {}).get("state") == "attention":
        return "failed"
    try:
        pin = identify(desktop, row["hwnd"], row["id"], agent)
        job = {"agent": agent, "id": row["id"], "hwnd": row["hwnd"], "pin": pin, "text": text}
        child = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--deliver"],
                               input=json.dumps(job).encode("ascii"), capture_output=True,
                               creationflags=subprocess.CREATE_NO_WINDOW, timeout=8)
    except OSError:
        return "failed"
    except subprocess.TimeoutExpired:
        return "uncertain"
    status = child.stdout.decode("ascii", "ignore").strip()
    return status if not child.returncode and status in ("sent", "failed") else "uncertain"


if __name__ == "__main__" and sys.argv[1:] == ["--deliver"]:
    payload = json.load(sys.stdin.buffer)
    if (payload.get("agent") in EXECUTABLES and re.fullmatch("[0-9a-f]{32}", payload["id"])
            and valid_submission(payload.get("text"))):
        print(submit(Console(payload), payload["text"]), flush=True)
