"""Run the Windows workbench in the signed-in user's desktop session."""

import argparse
import ctypes
from ctypes import wintypes
from datetime import datetime
import hashlib
import http.client
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import time
import urllib.request
import winreg

from agent_windows import WindowsDesktop
from workbench_diagnostics import trace_event


ROOT = Path(__file__).resolve().parent
DEFAULT_PORT = 18765
STOP_EXIT = 73
NO_WINDOW = subprocess.CREATE_NO_WINDOW
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def bind(library, name, result, *arguments):
    function = getattr(library, name)
    function.restype, function.argtypes = result, arguments
    return function


kernel = ctypes.WinDLL("kernel32", use_last_error=True)
create_mutex = bind(kernel, "CreateMutexW", wintypes.HANDLE, wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
release_mutex = bind(kernel, "ReleaseMutex", wintypes.BOOL, wintypes.HANDLE)
wait = bind(kernel, "WaitForSingleObject", wintypes.DWORD, wintypes.HANDLE, wintypes.DWORD)
wait_any = bind(kernel, "WaitForMultipleObjects", wintypes.DWORD, wintypes.DWORD,
                ctypes.POINTER(wintypes.HANDLE), wintypes.BOOL, wintypes.DWORD)
open_event = bind(kernel, "OpenEventW", wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
signal_event = bind(kernel, "SetEvent", wintypes.BOOL, wintypes.HANDLE)
close_event = bind(kernel, "CloseHandle", wintypes.BOOL, wintypes.HANDLE)


def request_trace(pid):
    handle = open_event(2, False, trace_event(pid))  # EVENT_MODIFY_STATE
    if not handle:
        return False
    try:
        return bool(signal_event(handle))
    finally:
        close_event(handle)


def system_times():
    times = [ctypes.c_ulonglong() for _ in range(3)]
    if kernel.GetSystemTimes(*(ctypes.byref(t) for t in times)):
        idle, system, user = (t.value for t in times)
        return idle, system + user
    return 0, 0


def resource_report(previous, current):
    total = current[1] - previous[1]
    cpu = f"{100 * (1 - (current[0] - previous[0]) / total):.0f}%" if total > 0 else "n/a"
    # MEMORYSTATUSEX starts with length and the percentage of physical memory in use.
    memory = (wintypes.DWORD * 16)(64)
    ram = f"{memory[1]}%" if kernel.GlobalMemoryStatusEx(ctypes.byref(memory)) else "n/a"
    return f"system CPU={cpu} RAM={ram}"


def chrome_path():
    key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"
    locations = [shutil.which("chrome.exe")]
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            locations.append(winreg.QueryValue(hive, key))
        except OSError:
            pass
    for name in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)"):
        if base := os.environ.get(name):
            locations.append(Path(base) / "Google/Chrome/Application/chrome.exe")
    return next((str(path) for path in locations if path and Path(path).is_file()), None)


def workbench_title(title, port):
    # Match just the app window, including the optional localized task counts.
    # A normal browser tab adds its own browser suffix.
    suffix = "" if port == DEFAULT_PORT else f" [{port}]"
    name, *details = title.split(" · ")
    if name not in ("Agent环境管理器" + suffix, "Agent Environment Manager" + suffix):
        return False
    if details in (["已断开"], ["Disconnected"]):
        return True
    return len(details) <= 4 and all(
        re.fullmatch(r"(?:未读|待确认|工作中|待核实|Unread|Confirm|Working|Check) [1-9][0-9]*", item)
        for item in details
    )


def chrome_window(desktop, port):
    windows = []
    visible = bind(ctypes.windll.user32, "IsWindowVisible", wintypes.BOOL, wintypes.HWND)

    @desktop.enum_proc
    def collect(hwnd, _):
        if visible(hwnd) and workbench_title(desktop.title(hwnd), port):
            if Path(desktop.owner_executable(hwnd) or "").name.lower() == "chrome.exe":
                windows.append(hwnd)
        return not windows

    desktop.enumerate(collect, 0)
    return windows[0] if windows else None


class Launcher:
    def __init__(self, args, event, desktop):
        self.args = args
        self.event = event
        self.desktop = desktop
        self.url = f"http://127.0.0.1:{args.port}/"
        self.log_path = args.root / f".proxy-manager-{args.port}.log"
        self.backend_log = args.root / f".proxy-manager-{args.port}-backend.log"
        self.pending_show = not args.no_browser
        self.last_open = float("-inf")
        self.opened = False
        self.last_times = system_times()
        self.health_detail = ""

    def log(self, message):
        try:
            if self.log_path.exists() and self.log_path.stat().st_size >= 2_000_000:
                self.log_path.replace(self.log_path.with_suffix(".previous.log"))
            with self.log_path.open("a", encoding="utf-8") as output:
                output.write(f"{datetime.now().isoformat(timespec='seconds')} {message}\n")
        except OSError:
            pass  # Diagnostic logging must never bring down a healthy service.

    def report(self, message):
        self.log(message)
        if not self.args.no_browser and not self.opened:
            ctypes.windll.user32.MessageBoxW(
                None, f"{message}\n\n{self.log_path}\n{self.backend_log}", "Agent环境管理器", 0x10)

    def ready(self, child=None, *, confirm=False):
        started = time.monotonic()
        reason = "unexpected service or PID"
        healthy = False
        stage = "recheck" if confirm else "connect"
        connected = sent = None
        try:
            if confirm:
                with OPENER.open(self.url + "api/health", timeout=10) as response:
                    health = json.loads(response.read(8192))
            else:
                connection = http.client.HTTPConnection("127.0.0.1", self.args.port, timeout=3)
                try:
                    connection.connect()
                    connected = time.monotonic()
                    stage = "send"
                    connection.request("GET", "/api/health")
                    sent = time.monotonic()
                    stage = "headers"
                    response = connection.getresponse()
                    if response.status != 200:
                        raise OSError(f"HTTP {response.status}")
                    stage = "body"
                    health = json.loads(response.read(8192))
                finally:
                    connection.close()
            stage = "identity"
            healthy = (health.get("app") == "socks2vless-manager"
                       and os.path.normcase(health["root"]) == os.path.normcase(str(self.args.root))
                       and (child is None or health.get("pid") == child.pid))
        except (OSError, ValueError, KeyError, TypeError, AttributeError, http.client.HTTPException) as exc:
            cause = getattr(exc, "reason", exc)
            reason = type(cause).__name__
        current = system_times()
        if not healthy:
            elapsed = round((time.monotonic() - started) * 1000)
            detail = f"{reason} stage={stage} elapsed={elapsed}ms"
            if connected is not None:
                detail += f" connect={(connected-started)*1000:.0f}ms"
            if sent is not None:
                detail += f" send={(sent-connected)*1000:.0f}ms"
            if child and elapsed >= 1000:
                detail += " trace=" + ("requested" if request_trace(child.pid) else "unavailable")
            self.health_detail = f"{detail} {resource_report(self.last_times, current)}"
        self.last_times = current
        return healthy

    def show(self):
        self.pending_show = False
        if window := chrome_window(self.desktop, self.args.port):
            if not self.desktop.focus(window):
                self.desktop.flash_window(window)
            self.opened = True
            return
        if time.monotonic() - self.last_open < 5:
            return
        if not (chrome := chrome_path()):
            self.report(f"找不到 Google Chrome。可手动打开 {self.url}")
            return
        command = [chrome]
        if self.args.chrome_profile:
            command.append(f"--profile-directory={self.args.chrome_profile}")
        command.append(f"--app={self.url}?workbench=app")
        try:
            subprocess.Popen(command, cwd=ROOT, creationflags=NO_WINDOW)
        except OSError as exc:
            self.report(f"无法打开 Google Chrome：{exc}")
            return
        self.opened = True
        self.last_open = time.monotonic()

    def update(self, healthy, milliseconds, child=None):
        if child is not None and hasattr(child, "_handle"):
            handles = (wintypes.HANDLE * 2)(self.event, int(child._handle))
            result = wait_any(2, handles, False, milliseconds)
        else:
            result = wait(self.event, milliseconds)
        if result == 0:
            self.pending_show = True
        if healthy and self.pending_show:
            self.show()

    def spawn(self):
        python = Path(sys.executable).with_name("python.exe")
        command = [str(python), "-u", str(ROOT / "proxy-manager.py"),
                   "--root", str(self.args.root), "--port", str(self.args.port), "--no-browser",
                   "--launcher-pid", str(os.getpid())]
        for option, path in (("--xray", self.args.xray), ("--profile-base", self.args.profile_base)):
            if path is not None:
                command.extend((option, str(path)))
        with self.backend_log.open("a", encoding="utf-8") as output:
            return subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                                    cwd=ROOT, creationflags=NO_WINDOW)

    def can_restart(self):
        from workbench_safety import watchdog_clear
        if watchdog_clear(self.args.root):
            time.sleep(.4)
            return watchdog_clear(self.args.root)
        self.log("Restart deferred: active or unverified Agent task")
        return False

    def supervise(self, child):
        started = time.monotonic()
        failures = 0
        healthy_once = False
        while child.poll() is None:
            healthy = self.ready(child)
            if child.poll() is not None:
                break
            if healthy:
                if failures:
                    self.log(f"Workbench PID {child.pid} recovered after {failures} failed checks")
                failures = 0
                if not healthy_once:
                    self.log(f"Workbench ready, PID {child.pid}")
                    healthy_once = True
            elif healthy_once:
                failures += 1
                self.log(f"Workbench PID {child.pid} health check {failures}/6: {self.health_detail}")
            if failures >= 6 or (not healthy_once and time.monotonic() - started > 45):
                self.log(f"Workbench PID {child.pid} starting independent recheck")
                if not self.ready(child, confirm=True):
                    if child.poll() is None and not self.can_restart():
                        self.update(False, 5000, child)
                        continue
                    if child.poll() is None:
                        self.log(f"Workbench PID {child.pid} recheck failed, restarting: {self.health_detail}")
                    break
                self.log(f"Workbench PID {child.pid} recheck passed, keeping service")
                failures = 0
                healthy_once = healthy = True
            self.update(healthy, 5000 if healthy_once else 350, child)
        if child.poll() is None:
            child.terminate()
        return child.wait(timeout=5)

    def run(self):
        # A manually started server may own this port. Keep it available until it exits.
        if self.ready():
            self.log("Reusing matching workbench started outside this launcher")
            while self.ready():
                self.update(True, 1500)

        delay = 1
        while True:
            started = time.monotonic()
            try:
                child = self.spawn()
            except OSError as exc:
                self.log(f"Workbench spawn failed: {exc}")
            else:
                while True:
                    try:
                        code = self.supervise(child)
                        break
                    except (OSError, subprocess.TimeoutExpired) as exc:
                        self.log(f"Supervisor error, leaving backend running: {exc}")
                        self.update(False, 3000)
                if code == STOP_EXIT:
                    self.log("Workbench stopped by user")
                    return
                self.log(f"Workbench PID {child.pid} exited with code {code}")
            if time.monotonic() - started >= 120:
                delay = 1
            self.log(f"Retrying workbench in {delay}s")
            self.update(False, delay * 1000)
            delay = min(60, delay * 2)
            while not self.can_restart():
                self.update(False, 5000)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--xray", type=Path)
    parser.add_argument("--profile-base", type=Path)
    parser.add_argument("--chrome-profile", default=os.environ.get("PROXY_DESK_CHROME_PROFILE"))
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")
    args.root = args.root.resolve()
    for attr in ("xray", "profile_base"):
        if path := getattr(args, attr):
            setattr(args, attr, path.resolve())
    args.root.mkdir(parents=True, exist_ok=True)
    name = hashlib.sha256(f"{os.path.normcase(str(args.root))}:{args.port}".encode()).hexdigest()
    desktop = WindowsDesktop()
    event = desktop.new_event(None, False, False, f"Local\\AgentWorkbenchShow-{name}")
    mutex = create_mutex(None, False, f"Local\\AgentWorkbench-{name}")
    if not event or not mutex:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        result = wait(mutex, 0)
        if result == 258:  # WAIT_TIMEOUT: another launcher owns the service.
            if not args.no_browser:
                if (window := chrome_window(desktop, args.port)) and desktop.focus(window):
                    return
                desktop.set_event(event)
            return
        if result not in (0, 0x80):  # WAIT_OBJECT_0 or WAIT_ABANDONED
            raise ctypes.WinError(ctypes.get_last_error())
        launcher = Launcher(args, event, desktop)
        try:
            launcher.run()
        finally:
            release_mutex(mutex)
    finally:
        desktop.close_handle(mutex)
        desktop.close_handle(event)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        if sys.stderr:
            raise
        ctypes.windll.user32.MessageBoxW(None, str(error), "Agent环境管理器", 0x10)
