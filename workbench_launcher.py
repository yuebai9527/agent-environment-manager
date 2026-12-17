"""Run the Windows workbench in the signed-in user's desktop session."""

import argparse
from collections import deque
import ctypes
from ctypes import wintypes
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import urllib.request
import winreg

from agent_windows import WindowsDesktop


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


def chrome_window(desktop, port):
    suffix = "" if port == DEFAULT_PORT else f" [{port}]"
    titles = {title + suffix for title in ("Agent环境管理器", "Agent Environment Manager")}
    windows = []
    visible = bind(ctypes.windll.user32, "IsWindowVisible", wintypes.BOOL, wintypes.HWND)

    @desktop.enum_proc
    def collect(hwnd, _):
        if visible(hwnd) and desktop.title(hwnd) in titles:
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

    def log(self, message):
        with self.log_path.open("a", encoding="utf-8") as output:
            output.write(f"{datetime.now().isoformat(timespec='seconds')} {message}\n")

    def report(self, message):
        self.log(message)
        if not self.args.no_browser and not self.opened:
            ctypes.windll.user32.MessageBoxW(
                None, f"{message}\n\n{self.log_path}\n{self.backend_log}", "Agent环境管理器", 0x10)

    def ready(self, child=None):
        try:
            with OPENER.open(self.url + "api/health", timeout=0.7) as response:
                health = json.loads(response.read(8192))
            return (health.get("app") == "socks2vless-manager"
                    and os.path.normcase(health["root"]) == os.path.normcase(str(self.args.root))
                    and (child is None or health.get("pid") == child.pid))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return False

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

    def update(self, healthy, milliseconds):
        if wait(self.event, milliseconds) == 0:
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

    def supervise(self, child):
        started = time.monotonic()
        failures = 0
        healthy_once = False
        while child.poll() is None:
            healthy = self.ready(child)
            if healthy:
                failures = 0
                if not healthy_once:
                    self.log(f"Workbench ready, PID {child.pid}")
                    healthy_once = True
            elif healthy_once:
                failures += 1
            if failures >= 4 or (not healthy_once and time.monotonic() - started > 20):
                self.log(f"Workbench PID {child.pid} failed health checks")
                break
            self.update(healthy, 1500 if healthy_once else 350)
        if child.poll() is None:
            child.terminate()
        return child.wait(timeout=5)

    def run(self):
        # A manually started server may own this port. Keep it available until it exits.
        if self.ready():
            self.log("Reusing matching workbench started outside this launcher")
            while self.ready():
                self.update(True, 1500)

        attempts = deque()
        while True:
            child = self.spawn()
            try:
                code = self.supervise(child)
            finally:
                if child.poll() is None:
                    child.terminate()
                    child.wait(timeout=5)
            if code == STOP_EXIT:
                self.log("Workbench stopped by user")
                return
            self.log(f"Workbench exited with code {code}")
            now = time.monotonic()
            attempts.append(now)
            while attempts[0] < now - 120:
                attempts.popleft()
            if len(attempts) > 3:
                self.report("工作台连续启动失败。关闭占用端口的程序或根据日志排查后，再打开工作台。")
                return
            self.update(False, 1000 * (2 ** (len(attempts) - 1)))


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
