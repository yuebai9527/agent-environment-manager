"""Local, bounded workbench timings. Never log request bodies, URLs or frame locals."""

from contextlib import contextmanager
from datetime import datetime
import os
from pathlib import Path
import sys
import threading
import time


ROUTES = frozenset("""
    health session state node-display agent-windows stop-workbench parse open-folder
    agent-script window-messages terminal terminal-script-policy null-browser upstream apply
    restore test generate-agent-script agent-environment node-credentials local-endpoint
    save-node save-note delete-node save-entry delete-entry
""".split())


def route_name(path):
    route = path.partition("?")[0].removeprefix("/api/")
    return route if route in ROUTES else "other"


def trace_event(pid):
    return f"Local\\AgentWorkbenchTrace-{pid}"


class Diagnostics:
    def __init__(self, root, port):
        self.path = Path(root) / f".proxy-manager-{port}-diagnostics.log"
        self.lock = threading.Lock()
        self.active = {}
        self.last_tick = time.monotonic()
        self.last_dump = float("-inf")

    def log(self, text):
        try:
            with self.lock:
                if self.path.exists() and self.path.stat().st_size >= 2_000_000:
                    self.path.replace(self.path.with_suffix(".previous.log"))
                with self.path.open("a", encoding="utf-8") as output:
                    output.write(f"{datetime.now().isoformat(timespec='milliseconds')} pid={os.getpid()} {text}\n")
        except OSError:
            pass

    @contextmanager
    def request(self, method, path):
        route = route_name(path)
        thread = threading.get_ident()
        start = time.monotonic()
        self.active[thread] = (method, route, start)
        try:
            yield
        finally:
            self.active.pop(thread, None)
            elapsed = time.monotonic() - start
            # Event streams and a three-second ConPTY long poll intentionally wait.
            if route != "agent-windows" and elapsed >= (4 if route == "terminal" else .5):
                self.log(f"slow request {method} {route} elapsed={elapsed * 1000:.0f}ms")

    def dump(self, reason):
        now = time.monotonic()
        if now - self.last_dump < 5:
            return
        self.last_dump = now
        active = self.active.copy()
        frames = sys._current_frames()
        lines = [f"snapshot reason={reason} tick_age={(now - self.last_tick) * 1000:.0f}ms threads={len(frames)}"]
        for tid, frame in frames.items():
            request = ""
            if tid in active:
                method, route, start = active[tid]
                request = f" {method} {route} elapsed={(now - start) * 1000:.0f}ms"
            stack = []
            while frame is not None and len(stack) < 40:
                code = frame.f_code
                stack.append(f"{os.path.basename(code.co_filename)}:{frame.f_lineno}:{code.co_name}")
                frame = frame.f_back
            lines.append(f"  thread={tid}{request} " + " <- ".join(stack))
        del frames
        self.log("\n".join(lines))

    def tick(self):
        now = time.monotonic()
        if now - self.last_tick > 2:
            self.dump("server-loop-delay")
        elif any(route in ("state", "health", "session") and now - start > 2
                 for _, route, start in self.active.copy().values()):
            self.dump("slow-request")
        self.last_tick = now
