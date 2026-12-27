"""Read local agent turns, restricted to a managed profile and an explicit session."""

from collections import Counter, defaultdict, OrderedDict
from contextlib import closing
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import threading
import time
from urllib.parse import unquote

from agent_windows import REPLY_GRACE_MS, resume_id, session_id
from wt_images import local_image, render_image
from wt_messages import digest


MAX_LINE = 8 * 1024 * 1024
MAX_ANSWER = 256 * 1024
TOLERANCE = 30_000


def fingerprint(text):
    return sha256(text.replace("\r\n", "\n").strip().encode("utf-8")).digest()


def codex_cancelled(event):
    """Only explicit user actions justify clearing a turn without a reply."""
    if event.get("type") == "turn_aborted":
        return event.get("reason") == "interrupted"
    count = event.get("num_turns")
    return event.get("type") == "thread_rolled_back" and type(count) is int and count > 0


def millis(value):
    if not isinstance(value, str):
        return 0
    try:
        return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000)
    except (ValueError, OverflowError, OSError):
        return 0


def readonly(path):
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.25)
    db.execute("PRAGMA query_only=ON")
    db.execute("PRAGMA trusted_schema=OFF")
    return closing(db)


def contained(folder, path):
    resolved = Path(str(path).removeprefix("\\\\?\\")).resolve()
    return resolved if resolved.is_relative_to(folder) and resolved.is_file() else None


def session_file(agent, home, sid):
    """Don't search other profiles, take a path from a hook, or pick the newest conversation."""
    if not session_id(sid):
        return None
    if agent == "antigravity":
        base = (Path.home() / ".gemini" / "antigravity-cli").resolve()
        return contained(base, base / "conversations" / (sid + ".db"))
    if not home or not Path(home).is_absolute():
        return None
    base = Path(home).resolve()
    if agent == "codex":
        indexes = sorted((int(match[1]), path) for path in base.glob("state_*.sqlite")
                         if (match := re.fullmatch(r"state_(\d+)\.sqlite", path.name)))
        for _, index in reversed(indexes):
            if not contained(base, index):
                continue
            with readonly(index) as db:
                try:
                    source = db.execute("SELECT rollout_path FROM threads WHERE id=?", (sid,)).fetchone()
                except sqlite3.OperationalError as error:
                    if "no such" in str(error):
                        continue
                    raise
            if source and source[0]:
                result = contained(base, source[0])
                if result and result.suffix == ".jsonl" and result.relative_to(base).parts[0] in (
                        "sessions", "archived_sessions"):
                    return result
                return None
        files = list((base / "sessions").glob("*/*/*/*" + sid + ".jsonl"))
        files.extend((base / "archived_sessions").glob("*" + sid + ".jsonl"))
    elif agent == "claude":
        files = list((base / "projects").glob("*/" + sid + ".jsonl"))
    elif agent == "gemini":
        files = [p for p in (base / ".gemini" / "tmp").glob("*/chats/session-*" + sid[:8] + "*")
                 if p.suffix in (".json", ".jsonl")]
    else:
        return None
    return contained(base, files[0]) if len(files) == 1 else None


def text_parts(content, kind="text"):
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(p["text"] for p in content if isinstance(p, dict) and p.get("type", kind) == kind
                     and isinstance(p.get("text"), str) and not p.get("thought"))


def wire(data):
    """Decode just the length-delimited and integer fields of agy's local steps."""
    if not isinstance(data, bytes):
        raise ValueError("Unknown step")
    offset = 0

    def number():
        nonlocal offset
        value = 0
        for shift in range(0, 70, 7):
            if offset >= len(data):
                break
            byte = data[offset]
            offset += 1
            value |= (byte & 127) << shift
            if byte < 128:
                return value
        raise ValueError("Invalid step integer")

    fields = {}
    while offset < len(data):
        tag = number()
        key, kind = tag >> 3, tag & 7
        if key == 0 or kind not in (0, 1, 2, 5):
            raise ValueError("Unknown step encoding")
        if kind == 0:
            fields[key] = number()
        else:
            size = number() if kind == 2 else 8 if kind == 1 else 4
            if offset + size > len(data):
                raise ValueError("Truncated step")
            fields[key] = data[offset:offset + size]
            offset += size
    return fields


class SessionReader:
    """One append cursor. Only retain prompt hashes and answers to requested turns."""
    def __init__(self, agent, sid, path):
        self.agent, self.sid, self.path = agent, sid, path
        self.signature = None
        self.offset = 0
        self.turn = None
        self.verified = False
        self.inputs = defaultdict(list)
        self.answers = {}
        self.waiting = set()
        self.pending = set()
        self.stopped_turns = {}
        self.stopped_messages = {}
        self.last_codex_turn = None
        self.turn_started = 0
        self.opening_inputs = {}
        self.final = ""
        self.event_inputs = []
        self.last_at = 0
        self.known = set()

    def prompt(self, text, when, wanted, *, source="response_item"):
        if not self.turn or not text.strip() or not when:
            return
        digest = fingerprint(text)
        started = 0
        if self.turn_started and source not in self.opening_inputs:
            # Codex may log its opening prompt after lengthy context compaction.
            # Both input formats can describe that prompt. A later input in
            # the same turn must qualify by its own timestamp.
            if not self.opening_inputs or digest in self.opening_inputs.values():
                started = self.turn_started
            self.opening_inputs[source] = digest
        if digest in wanted:
            if source == "event_msg":
                self.event_inputs.append((digest, when, started))
            else:
                self.inputs[digest].append((when, self.turn, started))
                self.waiting.add(self.turn)

    def answer(self, turn, text, when):
        if turn in self.waiting and isinstance(text, str) and text.strip() and len(text) <= MAX_ANSWER:
            self.answers[turn] = (text.strip(), when)

    def codex(self, item, when, wanted):
        kind, data = item.get("type"), item.get("payload")
        if not isinstance(data, dict):
            return
        event = data.get("type")
        if kind == "session_meta":
            if session_id(data.get("id") or data.get("session_id")) != self.sid:
                raise ValueError("Session mismatch")
            self.verified = True
        elif not self.verified:
            return
        elif kind == "event_msg" and event in ("task_started", "turn_started"):
            self.turn = data.get("turn_id")
            self.last_codex_turn = self.turn
            self.turn_started = when
            self.opening_inputs.clear()
            self.final = ""
            self.event_inputs = []
        elif kind == "event_msg" and event == "user_message" and self.turn:
            message = data.get("message")
            if isinstance(message, str):
                self.prompt(message, when, wanted, source="event_msg")
        elif kind == "response_item" and event == "message" and self.turn:
            if data.get("role") == "user":
                self.prompt(text_parts(data.get("content"), "input_text"), when, wanted)
            elif data.get("role") == "assistant" and data.get("phase") == "final_answer":
                self.final = text_parts(data.get("content"), "output_text")
        elif kind == "event_msg" and (event in ("task_complete", "turn_complete", "turn_aborted")
                                      or codex_cancelled(data)):
            turn = data.get("turn_id")
            if event in ("turn_aborted", "thread_rolled_back"):
                # A rollback may follow an abort. Never discard an archived reply
                # or apply a late cancellation to a newer submission.
                latest = self.last_codex_turn
                if not latest or turn not in (None, latest) or latest in self.answers:
                    return
                turn = latest
                self.stopped_turns[turn] = "cancelled" if codex_cancelled(data) else "aborted"
            if turn and turn == self.turn:
                fallback = {digest for digest, _, _ in self.event_inputs
                            if not any(t == turn for _, t, _ in self.inputs[digest])}
                for digest, stamp, started in self.event_inputs:
                    if digest in fallback:
                        self.inputs[digest].append((stamp, turn, started))
                        self.waiting.add(turn)
                if event in ("task_complete", "turn_complete"):
                    self.answer(turn, data.get("last_agent_message") or self.final, when)
            if turn == self.turn:
                self.turn = None
                self.final = ""
                self.event_inputs.clear()

    def claude(self, item, when, wanted):
        if item.get("isSidechain") or item.get("isMeta") or session_id(item.get("sessionId")) != self.sid:
            return
        message = item.get("message")
        if not isinstance(message, dict):
            return
        content = message.get("content")
        if item.get("type") == "user":
            if isinstance(content, list) and any(isinstance(p, dict) and p.get("type") == "tool_result"
                                                 for p in content):
                return
            self.turn = item.get("uuid") or str(self.offset)
            self.prompt(text_parts(content), when, wanted)
        elif item.get("type") == "assistant" and message.get("stop_reason") in ("end_turn", "stop_sequence"):
            self.answer(self.turn, text_parts(content), when)
            self.turn = None

    def gemini(self, item, when, wanted):
        if "sessionId" in item:
            if session_id(item["sessionId"]) != self.sid:
                raise ValueError("Session mismatch")
            self.verified = True
        if not self.verified:
            return
        if item.get("type") == "user":
            self.turn = item.get("id") or str(self.offset)
            self.prompt(text_parts(item.get("content")), when, wanted)
        elif item.get("type") == "gemini" and not item.get("toolCalls"):
            self.answer(self.turn, text_parts(item.get("content")), when)

    def agy(self, wanted):
        with readonly(self.path) as db:
            if not db.execute("SELECT 1 FROM trajectory_meta WHERE cascade_id=?", (self.sid,)).fetchone():
                raise ValueError("Session mismatch")
            for idx, kind, status, fmt, raw in db.execute(
                    "SELECT idx, step_type, status, step_format, CASE WHEN length(step_payload)<=? "
                    "THEN step_payload END FROM steps WHERE idx>=? AND step_type IN (14,15) ORDER BY idx",
                    (MAX_LINE, self.offset)):
                if status != 3:
                    break  # Revisit unfinished steps next time.
                self.offset = idx + 1
                if fmt != 0 or not raw:
                    self.turn = None
                    continue
                step = wire(raw)
                if step.get(1) != kind or step.get(4) != status:
                    raise ValueError("Unexpected step type")
                stamp = wire(wire(step[5])[1])
                when = stamp[1] * 1000 + stamp.get(2, 0) // 1_000_000
                self.last_at = max(when, self.last_at)
                if kind == 14:
                    self.turn = str(idx)
                    text = wire(step[19]).get(2, b"")
                    self.prompt(text.decode(), when, wanted)
                elif self.turn:
                    result = wire(step[20])
                    # Field 7 carries a tool call. Only accept the final displayed answer.
                    if 7 not in result and result.get(1) and result[1] == result.get(8):
                        self.answer(self.turn, result[1].decode(), when)
                        self.turn = None

    def read(self, requests, stopped=lambda: False):
        """Match exact input in a verified session near its submission or opening turn start."""
        wanted = {digest for _, digest, _ in requests}
        stat = self.path.stat()
        signature = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
        old = self.signature
        # Handle replacement/truncation and a submission recorded after its event was consumed.
        if old and (old[:2] != signature[:2] or stat.st_size < self.offset or
                    (old != signature and stat.st_size <= old[2]) or
                    any(mid not in self.known and when <= self.last_at + 2000 for mid, _, when in requests)):
            self.__init__(self.agent, self.sid, self.path)
        if self.agent == "antigravity":
            self.agy(wanted)
        elif self.agent == "gemini" and self.path.suffix == ".json":
            if self.signature != signature or any(mid not in self.known for mid, _, _ in requests):
                if stat.st_size > MAX_LINE:
                    raise ValueError("Legacy session too large")
                self.__init__(self.agent, self.sid, self.path)
                item = json.loads(self.path.read_bytes())
                self.gemini(item, 0, wanted)
                for self.offset, event in enumerate(item.get("messages", []), 1):
                    self.gemini(event, millis(event.get("timestamp")), wanted)
        elif signature != self.signature:
            parse = getattr(self, self.agent)
            with self.path.open("rb") as stream:
                stream.seek(self.offset)
                while not stopped():
                    raw = stream.readline(MAX_LINE + 1)
                    if not raw:
                        break
                    if len(raw) > MAX_LINE:
                        while raw and not raw.endswith(b"\n"):
                            raw = stream.readline(MAX_LINE)
                        self.offset = stream.tell()
                        self.turn = None
                        continue
                    try:
                        item = json.loads(raw)
                    except (ValueError, UnicodeError):
                        if not raw.endswith(b"\n"):
                            break
                        self.turn = None
                        self.offset = stream.tell()
                        continue
                    self.offset = stream.tell()
                    if not isinstance(item, dict):
                        continue
                    when = millis(item.get("timestamp"))
                    self.last_at = max(self.last_at, when)
                    parse(item, when, wanted)
        self.signature = signature
        self.known = {mid for mid, _, _ in requests}
        candidates = defaultdict(list)
        uses = Counter()
        for mid, digest, sent in requests:
            for when, turn, started in self.inputs.get(digest, ()):
                if (abs(when - sent) <= TOLERANCE or
                        (started and max(sent, started) <= when and abs(started - sent) <= TOLERANCE)):
                    hit = (turn, when, digest)
                    candidates[mid].append(hit)
                    uses[hit] += 1
        matched = {}
        self.pending.clear()
        self.stopped_messages.clear()
        for mid, hits in candidates.items():
            if len(hits) != 1 or uses[hits[0]] != 1:
                continue
            turn, when, _ = hits[0]
            if turn in self.stopped_turns:
                self.stopped_messages[mid] = self.stopped_turns[turn]
                continue
            if turn not in self.answers:
                self.pending.add(mid)
                continue
            text, completed = self.answers[turn]
            if completed and completed >= when - 1000:
                key = sha256(f"{self.agent}/{self.sid}/{turn}".encode()).hexdigest()
                matched[mid] = (key, self.agent, text, completed)
        return matched

    def retain_pending(self, requests, saved):
        # Keep the append cursor, but release answers already stored in SQLite.
        wanted = {digest for mid, digest, _ in requests if mid not in saved}
        for key in self.inputs.keys() - wanted:
            del self.inputs[key]
        self.waiting = {turn for events in self.inputs.values() for _, turn, _ in events}
        for turn in self.stopped_turns.keys() - self.waiting:
            del self.stopped_turns[turn]
        for turn in self.answers.keys() - self.waiting:
            del self.answers[turn]


class TerminalReader(SessionReader):
    """Incremental public conversation events only. Never interpret PTY bytes as messages."""
    def __init__(self, agent, sid, path):
        super().__init__(agent, sid, path)
        self.prompts = []
        self.sources = Counter()
        self.turn_key = None

    def key(self, turn):
        return sha256(f"{self.agent}/{self.sid}/{turn}".encode()).hexdigest()

    def prompt(self, text, when, wanted, *, source="public"):
        if not self.turn or not isinstance(text, str) or not text.strip() or when < self.since:
            return
        if self.turn_key != self.turn:
            self.sources.clear()
            self.turn_key = self.turn
        # Both Codex event formats can describe the same user action.
        # Keep intentional repeated submissions within the same turn.
        digest = fingerprint(text)
        self.sources[source, digest] += 1
        number = self.sources[source, digest]
        if any(n >= number for (other, d), n in self.sources.items() if other != source and d == digest):
            return
        turn = self.key(self.turn)
        event = sha256(f"{turn}/{digest.hex()}/{number}".encode()).hexdigest()
        self.prompts.append((event, turn, text.strip(), when))

    def answer(self, turn, text, when):
        if turn and when >= self.since and isinstance(text, str) and text.strip() and len(text) <= MAX_ANSWER:
            self.answers[self.key(turn)] = (text.strip(), when)

    def codex(self, item, when, wanted):
        data = item.get("payload")
        if not isinstance(data, dict):
            return
        if item.get("type") == "session_meta":
            super().codex(item, when, wanted)
            return
        if not self.verified or item.get("type") != "event_msg" or data.get("thread_id", self.sid) != self.sid:
            return
        kind = data.get("type")
        turn = data.get("turn_id") or self.turn
        if kind in ("task_started", "turn_started"):
            self.turn, self.final = turn, ""
        elif kind in ("turn_aborted", "thread_rolled_back"):
            if not turn or turn == self.turn:
                self.turn, self.final = None, ""
        elif kind in ("task_complete", "turn_complete") and turn == self.turn:
            self.answer(turn, data.get("last_agent_message") or self.final, when)
            self.turn, self.final = None, ""
        elif kind == "user_message":
            self.turn = turn
            self.prompt(data.get("message"), when, wanted, source=kind)
        elif kind == "item_completed" and isinstance(data.get("item"), dict):
            content = data["item"]
            if content.get("type") == "UserMessage":
                if self.turn != turn:
                    self.turn, self.final = turn, ""
                parts = content.get("content")
                message = text_parts(parts)
                if isinstance(parts, list):
                    files = [p["path"] for p in parts if isinstance(p, dict) and p.get("type") == "local_image"
                             and isinstance(p.get("path"), str)]
                    message = "\n".join([*files, message])
                self.prompt(message, when, wanted, source=kind)
            elif content.get("type") == "AgentMessage" and content.get("phase") == "final_answer" and self.turn == turn:
                self.final = text_parts(content.get("content"), "Text")


def reply_images(text, directory, workspace):
    """Only local Markdown images inside the project or workbench screenshot folder."""
    roots = [(workspace / "data" / "screenshots").resolve()]
    project = None
    if isinstance(directory, str) and re.match(r"^[a-zA-Z]:[\\/]", directory):
        project = Path(directory).resolve()
        if project != Path(project.anchor):
            roots.append(project)
    results, seen = [], set()
    for match in re.finditer(r"!\[[^\]\n]{0,300}\]\(([^)\n]{1,2048})\)", text):
        raw = unquote(match[1].strip().strip("<>"))
        if raw.startswith(("\\", "//")) or "://" in raw or ":" in raw[2:] or "\0" in raw:
            continue
        path = Path(raw)
        if not path.is_absolute():
            if not project or path.drive or path.root:
                continue
            path = project / path
        try:
            if not any(path.is_relative_to(base) for base in roots):
                continue
            path = path.resolve()
            if path in seen or not any(path.is_relative_to(base) for base in roots) or not local_image(path):
                continue
            seen.add(path)
            results.append((str(path), digest(path), render_image(path)))
        except (OSError, ValueError):
            continue
        if len(results) >= 12:
            break
    return results


def terminal_outcome(agent, home, sid, started, *, latest=False):
    """Resolve title-only activity against the end of an identified transcript."""
    path = session_file(agent, home, sid)
    if agent == "antigravity" and path and latest:
        with readonly(path) as db:
            if not db.execute("SELECT 1 FROM trajectory_meta WHERE cascade_id=?", (sid,)).fetchone():
                return None
            last = db.execute("SELECT step_type,status,step_format,step_payload FROM steps ORDER BY idx DESC LIMIT 1").fetchone()
            if last and last[:3] == (15,3,0):
                result = wire(wire(last[3])[20])
                if 7 not in result and result.get(1) and result[1] == result.get(8):
                    return "done"
        return None
    if not path or path.suffix != ".jsonl":
        return None
    with path.open("rb") as stream:
        if agent != "claude":
            first = json.loads(stream.readline(512 * 1024))
            if not isinstance(first, dict):
                return None
            identity = first.get("sessionId")
            if agent == "codex":
                payload = first.get("payload")
                if first.get("type") != "session_meta" or not isinstance(payload, dict):
                    return None
                identity = payload.get("id") or payload.get("session_id")
            if session_id(identity) != sid:
                return None
        size = stream.seek(0, 2)
        stream.seek(max(0, size - 512 * 1024))
        if stream.tell():
            stream.readline(512 * 1024)  # Discard the partial line.
        tail = stream.read(512 * 1024)
    for raw in reversed(tail.splitlines()):
        if not raw.strip():
            continue
        item = json.loads(raw)
        if not isinstance(item, dict):
            return None
        at = millis(item.get("timestamp"))
        if not at:
            return None
        kind = item.get("type")
        if at < started:
            # Codex also animates its title while navigating history. Only a
            # previously finished turn can establish that the session was idle.
            # Leave a margin in case the title lagged an actual submission.
            if agent == "codex" and at < started - 2000 and kind == "event_msg":
                old = item.get("payload") or {}
                if old.get("type") in ("task_complete", "turn_complete") or codex_cancelled(old):
                    return "idle"
            return None
        if agent == "codex" and kind == "event_msg":
            event = item.get("payload") or {}
            if codex_cancelled(event):
                return "idle"
            if event.get("type") in ("task_started", "turn_started", "user_message", "turn_aborted"):
                return None
            if event.get("type") in ("task_complete", "turn_complete"):
                return "done" if event.get("last_agent_message") else None
        elif agent == "codex" and kind == "response_item" and (item.get("payload") or {}).get("role") == "user":
            return None
        elif agent == "claude" and not item.get("isSidechain") and not item.get("isMeta"):
            if kind in ("user", "assistant"):
                final = (item.get("message") or {}).get("stop_reason") in ("end_turn", "stop_sequence")
                return "done" if kind == "assistant" and session_id(item.get("sessionId")) == sid and final else None
        elif agent == "gemini" and kind in ("user", "gemini"):
            return "done" if kind == "gemini" and item.get("content") and not item.get("toolCalls") else None
    return None


class ReplySync:
    """A single lazy worker; no transcript access on HTTP or WT tracking threads."""
    def __init__(self, tracker, history):
        self.tracker, self.history = tracker, history
        self.readers = OrderedDict()
        self.wake = threading.Event()
        self.start_lock = threading.Lock()
        self.thread = None
        self.running = False
        self.closing = False
        self.diagnostics = None
        self.hints = {}
        self.checked_quiet = {}
        self.terminals = {}
        self.finished = {}
        self.pending_terminals = {}
        self.next_native = None

    def schedule(self, identifier=None):
        with self.start_lock:
            if self.closing:
                return
            self.wake.set()
            if not self.thread or not self.thread.is_alive():
                self.thread = threading.Thread(target=self.run, name="wt-replies", daemon=True)
                self.thread.start()

    def close(self):
        self.closing = True
        self.wake.set()
        if self.thread:
            self.thread.join(timeout=1)

    def run(self):
        timeout = None
        while not self.closing:
            requested = self.wake.wait(timeout)
            if self.closing:
                return
            self.running = True
            self.wake.clear()
            try:
                # A PTY tick only checks append cursors. The native WT retry
                # schedule stays independent, even with several idle PTYs.
                if requested or (self.next_native is not None and time.monotonic() >= self.next_native):
                    timeout = self.sync_once()
                else:
                    with self.tracker.condition:
                        managed = {key:r.copy() for key,r in self.tracker.managed.items() if r.get("embeddedId")}
                    timeout = self.sync_terminals(managed)
                    if self.next_native is not None:
                        remaining = max(0, self.next_native - time.monotonic())
                        timeout = min(timeout, remaining) if timeout else remaining
            except Exception as exc:
                self.report("history", exc)
                timeout = 5
                self.next_native = time.monotonic() + 5
            finally:
                self.running = False

    def report(self, label, exc):
        if self.diagnostics:
            self.diagnostics.log(f"reply sync {label} {type(exc).__name__}")

    def check_terminal_outcomes(self, managed, now):
        self.checked_quiet = {key: stamp for key, stamp in self.checked_quiet.items()
                              if key in managed and (managed[key].get("work") or {}).get("quiet") == stamp}
        if not any((r.get("work") or {}).get("quiet") for r in managed.values() if not r.get("closed")):
            return None
        sessions = {}
        for key, row in managed.items():
            if row.get("closed") or not row.get("profile"):
                continue
            agent, home = row["profile"][:2]
            if agent not in ("codex", "claude", "gemini"):
                continue
            sid = session_id(row.get("replySession")) or resume_id(agent, row.get("arguments", ""))
            if sid:
                sessions[key] = (agent, home, sid)
        uses = Counter(sessions.values())
        retry = False
        for key, identity in sessions.items():
            row = managed[key]
            work = row.get("work") or {}
            quiet = work.get("quiet")
            # A Codex completion can arrive after the title has settled. For
            # submitted messages only an exact prompt match may resolve the turn.
            recheck = work.get("state") == "unknown" and identity[0] == "codex"
            if (not quiet or work.get("message") or uses[identity] != 1 or self.closing or
                    self.checked_quiet.get(key) == quiet or
                    (not recheck and work.get("state") != "working")):
                continue
            if recheck and now - quiet >= REPLY_GRACE_MS:
                self.checked_quiet[key] = quiet
            try:
                outcome = terminal_outcome(*identity, work["at"])
            except (OSError, ValueError, sqlite3.Error, AttributeError, TypeError):
                outcome = None
            if outcome == "idle" and now - quiet < 2000 and not recheck:
                retry = True  # Give the Agent time to flush the last event.
            elif outcome in ("idle", "done"):
                self.tracker.terminal_result(key, row, outcome)
            elif now - quiet < (REPLY_GRACE_MS if identity[0] == "codex" else 8000):
                retry = True
        return 2 if retry else None

    def finish_terminal(self, row):
        # Called while the tracker lock is held. Defer all file I/O.
        self.finished[row["embeddedId"]] = row
        self.schedule()

    def sync_terminals(self, managed):
        with self.tracker.condition:
            finished, self.finished = self.finished, {}
        active = {row["embeddedId"]: row for row in managed.values() if row.get("embeddedId")}
        sources = {}
        for runtime, row in (active | finished).items():
            profile, since = row.get("profile"), row.get("embeddedStarted")
            if not profile or type(since) is not int or since <= 0:
                continue
            agent, home = profile[:2]
            if agent not in ("codex", "claude", "gemini", "antigravity"):
                continue
            with self.tracker.condition:
                at, actual = self.tracker.read_reply(dict(row, stateToken=runtime))
            sid = session_id(row.get("embeddedSession"))
            if actual and at >= since:
                if sid and actual != sid:
                    continue
                sid = actual
            if sid:
                sources[runtime] = (agent, home, sid)
        pending = {}
        uses = Counter(sources.values())
        for runtime, identity in sources.items():
            if self.closing:
                break
            agent, home, sid = identity
            row = finished.get(runtime) or active[runtime]
            identifier = row["id"]
            if uses[identity] != 1:
                continue
            try:
                reader = self.terminals.get(runtime)
                if not reader or reader.sid != sid or not reader.path.is_file():
                    path = session_file(agent, home, sid)
                    if not path:
                        continue
                    reader = self.terminals[runtime] = TerminalReader(agent, sid, path)
                    reader.since = row["embeddedStarted"]
                reader.read([], lambda: self.closing)
                if reader.turn and runtime not in finished:
                    pending[identifier] = reader.key(reader.turn)
                if self.closing or not (reader.prompts or reader.answers):
                    continue
                current = self.tracker.record(identifier)
                if not current or current.get("profile") != row.get("profile"):
                    continue
                added, links = self.history.import_terminal(row, agent, reader.prompts, reader.answers)
                if links:
                    pictures = {}
                    for key, _, body, _ in links.values():
                        if "![" in body and key not in pictures:
                            pictures[key] = reply_images(body, row.get("cwd"), self.history.database.parent.parent)
                    self.history.attach(identifier, links, pictures)
                reader.prompts.clear()
                reader.answers.clear()
                if added:
                    self.tracker.update_message_counts(self.history.counts())
                if added or links:
                    self.tracker.history_changed(identifier)
            except Exception as exc:
                self.terminals.pop(runtime, None)
                self.report("terminal-" + agent, exc)
        previous, self.pending_terminals = self.pending_terminals, pending
        for identifier in previous.keys() - pending.keys():
            self.tracker.history_changed(identifier)
        for runtime in list(self.terminals):
            if runtime not in active:
                self.terminals.pop(runtime)
        return 3 if active else None

    def sync_once(self):
        with self.tracker.condition:
            managed = {key: row.copy() for key, row in self.tracker.managed.items()}
        terminal_retry = self.sync_terminals(managed)
        jobs = defaultdict(list)
        hints = {}
        owner = {}
        now = time.time_ns() // 1_000_000
        for record in self.history.pending():
            row = managed.get(record["window"])
            if not row or not row.get("profile"):
                continue
            agent, home = row["profile"][:2]
            if agent not in ("codex", "claude", "gemini", "antigravity"):
                continue
            sid = session_id(row.get("replySession")) or resume_id(agent, row.get("arguments", ""))
            if not sid:
                hints[record["id"]] = (record["window"], "noSession")
                continue
            owner[record["id"]] = record["window"]
            jobs[agent, home, sid].append((record["id"], fingerprint(record["body"]), record["created"]))

        retry = self.check_terminal_outcomes(managed, now)
        for key, prompts in jobs.items():
            if self.closing:
                break
            agent, home, sid = key
            found = {}
            reader = None
            try:
                path = session_file(agent, home, sid)
                if path:
                    reader = self.readers.get(key)
                    if not reader or reader.path != path:
                        reader = self.readers[key] = SessionReader(agent, sid, path)
                    self.readers.move_to_end(key)
                    if len(self.readers) > 12:
                        self.readers.popitem(last=False)
                    found = reader.read(prompts, lambda: self.closing)
                    saved = self.save_matches(found, owner, managed)
                    reader.retain_pending(prompts, saved)
                    found = saved
            except Exception as exc:
                self.readers.pop(key, None)
                self.report(agent, exc)
            # Hooks may be disabled. Keep following the window's current
            # submission even when a long task outlives the history retry limit.
            for mid, _, sent in prompts:
                if mid in found:
                    self.tracker.message_progress(owner[mid], mid, "done")
                    continue
                if reader and mid in reader.stopped_messages:
                    phase = reader.stopped_messages[mid]
                    self.tracker.message_progress(owner[mid], mid, phase)
                    hints[mid] = (owner[mid], "cancelled" if phase == "cancelled" else "unlinked")
                    continue
                row = managed[owner[mid]]
                work = row.get("work") or {}
                current = work.get("message") == mid
                active = current and work.get("state") in ("working", "attention")
                quiet = work.get("quiet") if current else None
                finishing = quiet and now - quiet < 120_000
                live = not row.get("closed") and (active or finishing or now - sent < 1_800_000)
                if live:
                    delay = 4 if now - sent < 120_000 else 15
                    if finishing and now - quiet < REPLY_GRACE_MS:
                        delay = 2
                    retry = min(retry or delay, delay)
                state = "unlinked" if reader else "noFile"
                if live and reader and mid in reader.pending:
                    self.tracker.message_progress(owner[mid], mid, "waiting")
                    state = "waiting"
                hints[mid] = (owner[mid], state)
        old, self.hints = self.hints, hints
        for identifier in {key for mid, (key, state) in hints.items() if old.get(mid) != (key, state)}:
            self.tracker.history_changed(identifier)
        self.next_native = time.monotonic() + retry if retry else None
        return min(terminal_retry, retry or terminal_retry) if terminal_retry else retry

    def save_matches(self, found, owner, managed):
        saved = set()
        groups = defaultdict(dict)
        turns = defaultdict(set)
        for mid, result in found.items():
            turns[result[0]].add(owner[mid])
            groups[owner[mid]][mid] = result
        for identifier, results in groups.items():
            row = managed[identifier]
            matches = {mid: value for mid, value in results.items() if len(turns[value[0]]) == 1}
            if not matches or self.closing:
                continue
            pictures = {}
            for turn, _, text, _ in matches.values():
                if turn not in pictures and "![" in text:
                    directory = row.get("argumentCwd") or row.get("cwd")
                    pictures[turn] = reply_images(text, directory, self.history.database.parent.parent)
            current = self.tracker.record(identifier)
            if current and all(current.get(k) == row.get(k)
                               for k in ("profile", "arguments", "stateToken", "replySession")):
                attached = self.history.attach(identifier, matches, pictures)
                if attached:
                    self.tracker.history_changed(identifier)
                if attached == len(matches):
                    saved.update(matches)
        return saved
