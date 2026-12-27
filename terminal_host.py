"""A local ConPTY host. The browser and the management service can both reconnect."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import ctypes
from itertools import islice
import json
import multiprocessing.connection as ipc
import os
from pathlib import Path
import queue
import re
import secrets
import subprocess
import sys
import threading
import time
import uuid

from agent_windows import APPROVAL_TITLE, SPINNER_FRAME, icon_key, stable_window_title
from win_conpty import PACKAGED, PseudoConsole
from workbench_diagnostics import Diagnostics


LEGACY_ENDPOINT = ".proxy-manager-terminal-host.json"
PREVIOUS_ENDPOINT = ".proxy-manager-terminal-host-v2.json"
ENDPOINT = ".proxy-manager-terminal-host-v5.json"
MAX_BUFFER = 4 * 1024 * 1024
MAX_CHUNK = 128 * 1024
MAX_SESSIONS = 24
TITLE = re.compile(r"\x1b\](?:0|2);([^\x07\x1b]{0,1024})(?:\x07|\x1b\\)")
OSC_PREFIX = re.compile(r"(?:\x1b\][^\x07\x1b]{0,1028}\x1b?|\x1b)\Z")
DEC_MODE = re.compile(r"\x1b(?:c|\[\?([0-9;]{1,96})([hl]))")
CSI_PART = re.compile(r"\x1b(?:\[[0-?]{0,96}[ -/]{0,8})?\Z")


class ReplayModes:
    """Track DEC modes at the *start* of the retained output, not at its end."""
    def __init__(self):
        self.enabled = set()
        self.partial = ""

    def discard(self, text):
        text = self.partial + text
        for match in DEC_MODE.finditer(text):
            if match[1] is None:
                self.enabled.clear()  # RIS
                continue
            for value in match[1].split(";"):
                if value in ("47", "1047", "1049"):
                    value = "1049"
                elif value in ("9", "1000", "1002", "1003"):
                    self.enabled.difference_update(("9", "1000", "1002", "1003"))
                elif value not in ("1", "1004", "1006", "1016", "2004"):
                    continue
                if match[2] == "h":
                    self.enabled.add(value)
                else:
                    self.enabled.discard(value)
        tail = CSI_PART.search(text, max(0, len(text)-106))
        self.partial = tail[0] if tail else ""

    def prefix(self):
        order = ("1049", "1", "1004", "2004", "1006", "1016", "9", "1000", "1002", "1003")
        return "".join(f"\x1b[?{mode}h" for mode in order if mode in self.enabled) + self.partial
LAUNCH = re.compile(
    r'(?im)^[ \t]*wt\.exe[ \t]+(?:new-tab[ \t]+)?(?:--inheritEnvironment[ \t]+)?'
    r'-d[ \t]+("[^"\r\n]+"|[^ \t\r\n&|<>]+)[ \t]+'
    r'((?:powershell|pwsh)(?:\.exe)?[ \t]+[^\r\n]*?-File[ \t]+[^\r\n]*?use-proxy-new\.ps1[^\r\n]*)$'
)


def embedded_script(text):
    """Run the same PowerShell command and BAT setup, replacing only WT's window creation."""
    text = text.replace("\r\n", "\n")
    def replace(match):
        directory = match[1].strip('"')
        return f'cd /d "{directory}" || exit /b 1\n{match[2]}'
    result, count = LAUNCH.subn(replace, text)
    if count != 1 or re.search(r"(?im)^[ \t]*wt\.exe\b", result):
        raise ValueError("Unsupported terminal launcher")
    return result.replace("\n", "\r\n")


def dimensions(payload):
    cols, rows = payload.get("cols"), payload.get("rows")
    if type(cols) is not int or type(rows) is not int or not (2 <= cols <= 600 and 1 <= rows <= 300):
        raise ValueError("Invalid terminal dimensions")
    return cols, rows


class Session:
    def __init__(self, host, spec):
        self.host = host
        self.id = uuid.uuid4().hex
        self.record_id = spec.get("recordId", self.id)
        self.cwd = spec.get("restore", {}).get("cwd", "")
        self.exit_at = None
        self.file = spec["file"]
        self.agent = spec["agent"]
        self.alias = spec["alias"]
        self.icon = spec.get("iconImage", "")
        self.emoji = "" if self.icon else spec.get("emoji", "")
        self.title = Path(self.file).stem
        self.started = time.time_ns() // 1_000_000
        self.exit = None
        self.exited = None
        self.reply_at = self.seen = 0
        self.sequence = self.length = self.delivered = 0
        self.blocks = deque()
        self.modes = ReplayModes()
        self.partial = ""
        self.last_reply_stamp = None
        self.state = host.root / f".proxy-manager-window-{self.id}.json"
        self.wrapper = (host.root / self.file).with_name(f".proxy-manager-embedded-{self.id}.bat")
        self.console = None
        self.resize_error = 0
        self.command_pid = 0
        self.submitting = False
        self.bracketed = False
        self.mode_tail = ""

    def start(self, spec):
        environment = os.environ.copy()
        environment.pop("NO_COLOR", None)
        environment.update(
            WT_SESSION=str(uuid.uuid4()), TERM="xterm-256color", COLORTERM="truecolor",
            PROXY_DESK_AGENT_WINDOW=self.id,
            PROXY_DESK_AGENT_WINDOW_LABEL=self.title,
            PROXY_DESK_AGENT_WINDOW_STATE=str(self.state),
            PROXY_DESK_AGENT_WINDOW_RESTORE=json.dumps(spec["restore"], ensure_ascii=False),
            PROXY_DESK_REPLY_PYTHON=sys.executable, PROXY_DESK_AGENT_SCRIPT=str(self.wrapper),
        )
        shell = Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe"
        try:
            self.state.write_bytes(b"{}")
            self.wrapper.write_bytes(spec["script"].encode("utf8"))
            self.console = PseudoConsole(shell, 'cmd.exe /d /v:off /s /c ""%PROXY_DESK_AGENT_SCRIPT%""',
                                         self.wrapper.parent, environment, dimensions(spec), self.output, self.finished,
                                         self.resized)
            self.command_pid = ctypes.windll.kernel32.GetProcessId(ctypes.c_void_p(self.console.process))
            self.host.diagnostics.log(f"start id={self.id[:8]} packaged={PACKAGED} size={self.console.size}")
        except Exception:
            self.cleanup()
            raise

    def cleanup(self):
        for path in (self.wrapper, self.state, self.state.with_suffix(".reply.json")):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

    def output(self, text):
        if not text:
            return
        with self.host.changed:
            # OSC titles can cross pipe reads. Keep only an unfinished escape.
            modes = self.mode_tail + text
            for change in re.finditer(r"\x1b\[\?2004([hl])", modes):
                self.bracketed = change[1] == "h"
            self.mode_tail = modes[-7:]
            combined = self.partial + text
            for match in TITLE.finditer(combined):
                title = stable_window_title(match[1].strip())
                if title and not title.startswith("ProxyDesk-Agent-") and title != self.title:
                    self.title = title
                    self.host.version += 1
            tail = OSC_PREFIX.search(combined, max(0, len(combined) - 1031))
            self.partial = tail[0] if tail else ""
            # A TUI can send thousands of tiny cursor updates between polls.
            # Combine only unpublished data. A cursor already returned to a
            # browser must always identify the same end of output.
            if (self.blocks and self.delivered < self.sequence
                    and len(self.blocks[-1][1]) + len(text) <= min(4096, MAX_CHUNK, MAX_BUFFER)):
                self.blocks[-1] = (self.sequence, self.blocks[-1][1] + text)
            else:
                self.sequence += 1
                self.blocks.append((self.sequence, text))
            self.length += len(text)
            while self.length > MAX_BUFFER or len(self.blocks) > 16384:
                _, removed = self.blocks.popleft()
                self.modes.discard(removed)
                self.length -= len(removed)
            self.host.changed.notify_all()

    def resized(self, previous, requested, code):
        if previous != requested or code:
            self.host.diagnostics.log(f"resize id={self.id[:8]} from={previous} to={requested} error={code}")
        with self.host.changed:
            if code or self.resize_error:
                self.resize_error = code
                self.host.version += 1
                self.host.changed.notify_all()

    def read_directory(self):
        try:
            if self.state.stat().st_size <= 32768:
                cwd = json.loads(self.state.read_text("utf-8-sig"))["cwd"]
                if isinstance(cwd, str) and Path(cwd).is_absolute() and "\x00" not in cwd and cwd != self.cwd:
                    self.cwd = cwd
                    return True
        except (OSError, TypeError, ValueError, KeyError):
            pass
        return False

    def finished(self, code):
        with self.host.changed:
            self.read_directory()
        self.cleanup()
        with self.host.changed:
            self.exit = code
            self.exited = time.monotonic()
            self.exit_at = time.time_ns() // 1_000_000
            self.host.version += 1
            self.host.changed.notify_all()
        self.host.diagnostics.log(f"exit id={self.id[:8]} code={code} first={self.console.stop_reason} size={self.console.size}")

    def read(self, since):
        if since == self.sequence or not self.blocks:
            return None
        reset = since < self.blocks[0][0] - 1 or since > self.sequence
        if reset:
            since = 0
        parts = []
        length = 0
        # A live consumer normally needs only the last one or two blocks.
        offset = max(0, since - self.blocks[0][0] + 1)
        if len(self.blocks) - offset <= 32:
            blocks = (self.blocks[i] for i in range(offset, len(self.blocks)))
        else:
            blocks = islice(self.blocks, offset, None)
        for sequence, text in blocks:
            parts.append(text)
            length += len(text)
            if length >= MAX_CHUNK:
                break
        self.delivered = max(self.delivered, sequence)
        return {"id": self.id, "text": "".join(parts), "cursor": sequence, "reset": reset,
                **({"modePrefix":self.modes.prefix()} if reset else {}),
                "more": sequence < self.sequence}

    def info(self, known_icons=()):
        state = ""
        if self.exit is None:
            if APPROVAL_TITLE.search(self.title):
                state = "attention"
            elif SPINNER_FRAME.search(self.title):
                state = "working"
            elif self.reply_at > self.seen:
                state = "done"
        key = icon_key(self.icon)
        return {"id": self.id, "file": self.file, "agent": self.agent, "title": self.title,
                "packagedConpty": PACKAGED, "recordId": self.record_id, "commandPid": getattr(self,"command_pid",0), "cwd": self.cwd, "exitAt": self.exit_at,
                "resizeError": self.resize_error,
                "emoji": self.emoji, "iconKey": key,
                **({"iconImage": self.icon} if key and key not in known_icons else {}),
                "alias": self.alias, "started": self.started, "exit": self.exit,
                "workState": state, "workAt": self.reply_at, "unreadReply": self.reply_at > self.seen,
                "closed": self.exit is not None,
                "cols": self.console.size[0], "rows": self.console.size[1]}


class TerminalHost:
    def __init__(self, root):
        self.root = root
        self.diagnostics = Diagnostics(root, "terminal")
        self.sessions = {}
        self.changed = threading.Condition()
        self.version = 0
        self.idle_since = time.monotonic()
        self.stopping = False

    def poll(self, payload):
        cursors = payload.get("cursors", {})
        known_icons = payload.get("knownIcons", [])
        if (not isinstance(known_icons, list) or len(known_icons) > MAX_SESSIONS
                or any(not isinstance(key, str) or len(key) != 64 for key in known_icons)):
            raise ValueError()
        if (not isinstance(cursors, dict) or len(cursors) > MAX_SESSIONS
                or any(type(value) is not int or value < 0 for value in cursors.values())):
            raise ValueError()
        def ready():
            return (self.version != payload.get("version") or
                    any(key in self.sessions and self.sessions[key].sequence != seq for key, seq in cursors.items()))
        with self.changed:
            if payload.get("wait") and self.sessions:
                self.changed.wait_for(ready, timeout=3)
            blocks = []
            for key, cursor in cursors.items():
                session = self.sessions.get(key)
                if session and (chunk := session.read(cursor)):
                    blocks.append(chunk)
            return {"version": self.version, "sessions": [s.info(known_icons) for s in self.sessions.values()],
                    "blocks": blocks}

    def submit_chat(self, spec):
        """Resolve the actual CLI, then check the same process again before Enter."""
        import wt_delivery as delivery
        def target(s):
            if (not s or s.exit is not None or s.record_id != spec["recordId"] or
                    s.agent not in delivery.EXECUTABLES or APPROVAL_TITLE.search(s.title)
                    or SPINNER_FRAME.search(s.title) or not s.bracketed):
                return None
            programs = delivery.process_index()
            shells = [pid for pid, p in programs.items() if p["ParentProcessId"] == s.command_pid
                      and p["Name"].lower() in ("powershell.exe", "pwsh.exe")]
            if len(shells) == 1:
                chain = delivery.agent_chain(programs, shells[0], s.agent)
                if chain:
                    return [(pid, delivery.process_stamp(pid)) for pid in chain]
        if not delivery.valid_submission(spec.get("text")):
            return {"error":"chat_invalid"}
        with self.changed:
            session = self.sessions.get(spec["id"])
            if not session:
                return {"error":"terminal_missing"}
            identity = target(session)
            if not identity or session.submitting:
                return {"error":"chat_not_ready"}
            session.submitting = True
        try:
            with self.changed:
                if self.sessions.get(session.id) is not session or target(session) != identity:
                    return {"error":"chat_changed"}
                session.console.send(("\x1b[200~" + spec["text"] + "\x1b[201~").encode())
            time.sleep(.5)
            with self.changed:
                if self.sessions.get(session.id) is not session or target(session) != identity:
                    return {"status":"uncertain"}
                session.console.send(b"\x1b[13;28;13;1;0;1_\x1b[13;28;13;0;0;1_")
                return {"status":"sent"}
        finally:
            session.submitting = False

    def action(self, payload):
        op = payload["operation"]
        if op == "poll":
            return self.poll(payload)
        if op == "chat":
            return self.submit_chat(payload)
        with self.changed:
            if op == "start":
                if self.stopping:
                    return {"error": "terminal_busy"}
                if len(self.sessions) >= MAX_SESSIONS:
                    return {"error": "terminal_limit"}
                session = Session(self, payload)
                session.start(payload)
                self.sessions[session.id] = session
            else:
                session = self.sessions.get(payload.get("id"))
                if not session:
                    return {"error": "terminal_missing"}
                if op == "close":
                    session.read_directory()
                    session.console.stop()
                    del self.sessions[session.id]
                    self.idle_since = time.monotonic()
                elif op == "rename":
                    session.alias = payload["alias"]
                    if "emoji" in payload or "iconImage" in payload:
                        session.emoji = payload.get("emoji", "")
                        session.icon = payload.get("iconImage", "")
                elif op == "seen":
                    if payload.get("at") == session.reply_at:
                        session.seen = session.reply_at
                elif session.exit is not None:
                    return {"error": "terminal_missing"}
                elif op == "input":
                    if session.submitting:
                        return {"error":"chat_busy"}
                    session.console.send(payload["data"].encode("utf8"))
                    return {"ok": True}
                elif op == "resize":
                    session.console.send(dimensions(payload))
                    return {"ok": True}
                else:
                    raise ValueError()
            self.version += 1
            self.changed.notify_all()
            return session.info()

    def respond(self, connection):
        with connection:
            try:
                if not connection.poll(5):
                    return
                result = self.action(json.loads(connection.recv_bytes(2 * 1024 * 1024)))
            except queue.Full:
                result = {"error": "terminal_busy"}
            except (OSError, EOFError, KeyError, ValueError, TypeError):
                result = {"error": "terminal_failed"}
            try:
                connection.send_bytes(json.dumps(result, ensure_ascii=False).encode("utf8"))
            except OSError:
                pass

    def maintain(self):
        with self.changed:
            for session in list(self.sessions.values()):
                if session.exited:
                    if not session.exit and time.monotonic() - session.exited > 600:
                        del self.sessions[session.id]
                        self.idle_since = time.monotonic()
                        self.version += 1
                    continue
                if session.read_directory():
                    self.version += 1
                    self.changed.notify_all()
                path = session.state.with_suffix(".reply.json")
                try:
                    stat = path.stat()
                    stamp = (stat.st_mtime_ns, stat.st_size)
                    if stat.st_size > 1024 or stamp == session.last_reply_stamp:
                        continue
                    event = json.loads(path.read_text("utf8"))
                    session.last_reply_stamp = stamp
                    if (event["agent"] == session.agent and type(event["at"]) is int
                            and session.reply_at < event["at"] <= time.time_ns() // 1_000_000 + 300_000):
                        session.reply_at = event["at"]
                        self.version += 1
                        self.changed.notify_all()
                except (OSError, ValueError, TypeError, KeyError):
                    continue
            self.stopping = not self.sessions and time.monotonic() - self.idle_since >= 30
            return not self.stopping


def pipe_address(key):
    return "\\\\.\\pipe\\AgentEnvironmentManager-" + key[:32]


def serve(root):
    # Avoid passing redirected service handles to clients on Windows 10.
    for number in (-10, -11, -12):
        ctypes.windll.kernel32.SetStdHandle(number, None)
    key = secrets.token_hex(48)
    listener = ipc.Listener(pipe_address(key), family="AF_PIPE", authkey=bytes.fromhex(key[32:]))
    endpoint = root / ENDPOINT
    tmp = endpoint.with_suffix("." + key[:8])
    tmp.write_text(key, encoding="ascii")
    os.replace(tmp, endpoint)
    host = TerminalHost(root)
    with ThreadPoolExecutor(max_workers=16) as pool:
        def accept():
            while not host.stopping:
                try:
                    client = listener.accept()
                except (EOFError, OSError, ipc.AuthenticationError):
                    continue
                if host.stopping:
                    client.close()
                    return
                pool.submit(host.respond, client)
        threading.Thread(target=accept, daemon=True).start()
        try:
            while host.maintain():
                time.sleep(1)
        finally:
            host.stopping = True
            if endpoint.exists() and endpoint.read_text("ascii") == key:
                endpoint.unlink(missing_ok=True)
            listener.close()


class TerminalClient:
    """Connect on demand to the workspace's private host. Only JSON travels over the pipe."""
    def __init__(self, root):
        self.root = root
        self.endpoint = root / ENDPOINT
        self.legacy = root / LEGACY_ENDPOINT
        self.older = (self.legacy, root / PREVIOUS_ENDPOINT, root / ".proxy-manager-terminal-host-v3.json",
                      root / ".proxy-manager-terminal-host-v4.json")
        self.start_lock = threading.Lock()

    def active(self):
        return self.endpoint.is_file() or any(path.is_file() for path in self.older)

    def connect(self, endpoint=None):
        try:
            key = (endpoint or self.endpoint).read_text("ascii")
            if not re.fullmatch("[0-9a-f]{96}", key):
                return None
            return ipc.Client(pipe_address(key), family="AF_PIPE", authkey=bytes.fromhex(key[32:]))
        except FileNotFoundError:
            return None
        except ipc.AuthenticationError as exc:
            raise OSError("Terminal host identity changed") from exc

    def call(self, payload):
        # A running console cannot move to another host. Keep old sessions
        # reachable while new sessions start under the updated runtime.
        older = [path for path in self.older if path.is_file()]
        if not older:
            return self.current(payload)
        operation = payload["operation"]
        if operation == "poll":
            current = self.endpoint.is_file()
            snapshot = dict(payload, wait=False) if len(older) + current > 1 else payload
            result = self.current(snapshot) if current else {}
            if "error" in result:
                return result
            for path in reversed(older):
                previous = self.connect(path)
                if not previous:
                    continue
                old = self.exchange(previous, snapshot)
                if "error" in old:
                    return old
                if not result:
                    result = old
                    continue
                result["sessions"] = old["sessions"] + result["sessions"]
                result["blocks"].extend(old["blocks"])
                result["version"] = f'{old["version"]}/{result["version"]}'
                result["mixedHosts"] = True
            return result or self.current(payload)
        if operation == "start":
            if len(self.call({"operation": "poll"})["sessions"]) >= MAX_SESSIONS:
                return {"error": "terminal_limit"}
        result = self.current(payload)
        for path in older:
            if operation == "chat":
                return {"error":"chat_legacy_host"} if result.get("error") == "terminal_missing" else result
            if result.get("error") != "terminal_missing":
                break
            previous = self.connect(path)
            if previous:
                result = self.exchange(previous, payload)
        return result

    def current(self, payload):
        connection = self.connect()
        if connection is None and payload["operation"] == "start":
            with self.start_lock:
                connection = self.connect()
                if connection is None:
                    process = subprocess.Popen([sys.executable, "-B", str(Path(__file__).resolve()), "--host", str(self.root)],
                                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                               creationflags=subprocess.CREATE_NO_WINDOW)
                    threading.Thread(target=process.wait, daemon=True).start()
                    end = time.monotonic() + 5
                    while time.monotonic() < end and process.poll() is None:
                        connection = self.connect()
                        if connection is not None:
                            break
                        time.sleep(.05)
                    if connection is None:
                        raise OSError("Terminal host unavailable")
        if connection is None:
            if payload["operation"] == "poll":
                return {"sessions": [], "blocks": [], "version": 0}
            return {"error": "terminal_missing"}
        return self.exchange(connection, payload)

    @staticmethod
    def exchange(connection, payload):
        with connection:
            connection.send_bytes(json.dumps(payload, ensure_ascii=False).encode("utf8"))
            if not connection.poll(8):
                raise TimeoutError()
            return json.loads(connection.recv_bytes(24 * 1024 * 1024))


if __name__ == "__main__" and len(sys.argv) == 3 and sys.argv[1] == "--host":
    serve(Path(sys.argv[2]).resolve())
