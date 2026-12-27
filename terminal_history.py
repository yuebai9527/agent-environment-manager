"""Bounded, volatile xterm screen snapshots and rendered scrollback pages."""
from collections import deque
from dataclasses import dataclass, field
from functools import lru_cache
import json
import re
import sqlite3
import threading
import zlib

from agent_windows import resume_id, session_id
from wt_sessions import MAX_ANSWER, MAX_LINE, SessionReader, session_file, terminal_outcome, text_parts


PAGE = 120
MAX_LINES = 10000
MAX_BYTES = 2 * 1024 * 1024


@lru_cache(maxsize=3)
def _codex_messages(path, sid, signature):
    """Only public user items and final replies, never tool output or context summaries."""
    turns = []
    current = ""
    verified = False
    with path.open("rb") as stream:
        while line := stream.readline(MAX_LINE + 1):
            if len(line) > MAX_LINE:
                while line and not line.endswith(b"\n"):
                    line = stream.readline(MAX_LINE + 1)
                continue
            if b'"event_msg"' not in line[:200] and b'"session_meta"' not in line[:200]:
                continue
            try:
                event = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            data = event.get("payload") if isinstance(event, dict) else None
            if not isinstance(data, dict):
                continue
            if event.get("type") == "session_meta":
                if session_id(data.get("id") or data.get("session_id")) != sid:
                    return ()
                verified = True
                continue
            if not verified or event.get("type") != "event_msg" or data.get("thread_id", sid) != sid:
                continue
            kind = data.get("type")
            if kind == "task_started":
                current = data.get("turn_id") or ""
            if kind == "thread_rolled_back":
                count = data.get("num_turns")
                if type(count) is int and count > 0:
                    del turns[-count:]
                current = ""
                continue
            key = data.get("turn_id") or current
            if not isinstance(key, str) or not key:
                continue
            item = data.get("item") if kind == "item_completed" else None
            prompt = answer = ""
            if isinstance(item, dict):
                if item.get("type") == "UserMessage":
                    prompt = text_parts(item.get("content"))
                elif item.get("type") == "AgentMessage" and item.get("phase") == "final_answer":
                    answer = text_parts(item.get("content"), "Text")
            elif kind == "user_message":
                prompt = data.get("message")
            elif kind == "agent_message" and data.get("phase") == "final_answer":
                answer = data.get("message")
            elif kind == "task_complete":
                answer = data.get("last_agent_message")
            if isinstance(prompt, str) and prompt.strip():
                if not turns or turns[-1]["key"] != key:
                    turns.append(dict(key=key, prompt=prompt.strip()[:65536], answer=""))
            if isinstance(answer, str) and answer.strip() and turns and turns[-1]["key"] == key:
                turns[-1]["answer"] = answer.strip()[:MAX_ANSWER]
    return tuple(turns)


class _Transcript(SessionReader):
    """Reuse the verified Claude, Gemini and agy decoders without importing history into the message store."""
    def __init__(self, agent, sid, path):
        super().__init__(agent, sid, path)
        self.turns = deque()
        self.characters = 0

    def _trim(self):
        while len(self.turns) > 512 or self.characters > 2_000_000:
            oldest = self.turns.popleft()
            self.characters -= len(oldest["prompt"]) + len(oldest["answer"])

    def prompt(self, text, when, wanted, **kwargs):
        if self.turn and text.strip():
            prompt = text.strip()[:65536]
            self.turns.append(dict(key=f"{self.sid}/{self.turn}", prompt=prompt, answer=""))
            self.characters += len(prompt)
            self._trim()

    def answer(self, turn, text, when):
        if self.turns and self.turns[-1]["key"] == f"{self.sid}/{turn}" and text.strip():
            answer = text.strip()[:MAX_ANSWER]
            self.characters += len(answer) - len(self.turns[-1]["answer"])
            self.turns[-1]["answer"] = answer
            self._trim()


@lru_cache(maxsize=3)
def _agent_messages(agent, path, sid, signature):
    reader = _Transcript(agent, sid, path)
    reader.read([])
    return tuple(reader.turns)


def terminal_navigation(windows, runtime, payload):
    """Only read turns from a session explicitly associated with this terminal."""
    with windows.condition:
        row = next((r for r in windows.managed.values() if r.get("embeddedId") == runtime), None)
        if not row or not row.get("profile") or row["profile"][0] not in ("codex", "claude", "gemini", "antigravity"):
            return {}
        agent, home = row["profile"][:2]
        sid = resume_id(agent, row.get("arguments", ""))
        reply = windows.checkpoint(windows.state_path(runtime).with_suffix(".reply.json"), 1024)
        if reply.get("agent") and reply["agent"] != agent:
            return {}
        actual = session_id(reply.get("session"))
        if actual and sid and actual != sid:
            return {}
        sid = actual or sid
    if not sid or (not home and agent != "antigravity"):
        return {}
    try:
        if payload.get("statusOnly") is True:
            since = payload.get("since")
            if type(since) is not int or since <= 0:
                return {}
            # Use the same bounded tail check as external WT. Never send the
            # prompt or the response body to a status poll.
            return {"outcome": terminal_outcome(agent, home, sid, since)}
        path = session_file(agent, home, sid)
        if not path:
            return {}
        stat = path.stat()
        signature = (stat.st_size, stat.st_mtime_ns, stat.st_ino)
        if agent == "codex":
            turns = _codex_messages(path, sid, signature)
        else:
            turns = _agent_messages(agent, path, sid, signature)
    except (OSError, ValueError, sqlite3.Error, KeyError, TypeError, IndexError):
        return {}
    key, anchor = payload.get("key"), payload.get("anchor")
    if payload.get("latest") is True and turns:
        matches = [len(turns)-1]
        key = turns[-1]["key"]
    elif isinstance(key, str) and key:
        matches = [i for i,t in enumerate(turns) if t["key"] == key]
    elif isinstance(anchor, str) and 0 < len(anchor) <= 2048:
        prefix = " ".join(re.sub(r"^(?:\[Image #\d+\]\s*)+", "", anchor).split()).rstrip(".… ")
        if not prefix:
            return {}
        matches = [i for i,t in enumerate(turns) if " ".join(t["prompt"].split()).startswith(prefix)]
    else:
        return {}
    if len(matches) != 1:
        return {}
    index = matches[0]
    result = dict(turns[index]) if key else {}
    if index:
        previous = turns[index-1]
        result["previous"] = {"key": previous["key"], "prompt": previous["prompt"][:1024]}
    return result


@dataclass
class History:
    cursor: int = 0
    screen: bytes = b""
    size: tuple = ()
    pages: deque = field(default_factory=deque)
    used: int = 0
    clipped: bool = False

    @property
    def head(self):
        return self.pages[-1][0] if self.pages else 0


class TerminalHistory:
    """Cache only rendered rows. Do not persist terminal contents to disk."""
    def __init__(self):
        self.lock = threading.Lock()
        self.records = {}
        self.published = {}
        self.serial = 0

    def observe(self, result, known):
        with self.lock:
            running = {s["id"] for s in result["sessions"] if s.get("exit") != 0}
            for key in known - running:
                self.records.pop(key, None)
                self.published.pop(key, None)
            for block in result["blocks"]:
                key = block["id"]
                if key not in running:
                    continue
                self.published[key] = max(block["cursor"], self.published.get(key, 0))

    def forget(self, key):
        with self.lock:
            self.records.pop(key, None)
            self.published.pop(key, None)

    def save(self, key, data, size):
        cursor, before = data.get("cursor"), data.get("before", 0)
        screen, pages = data.get("screen"), data.get("pages")
        if (type(cursor) is not int or cursor <= 0 or type(before) is not int or before < 0
                or not isinstance(screen, str) or not isinstance(pages, list)
                or len(pages) > MAX_LINES // PAGE or not all(isinstance(page, str) for page in pages)):
            raise ValueError()
        packed = zlib.compress(screen.encode(), 1)
        chunks = [zlib.compress(page.encode(), 1) for page in pages]
        with self.lock:
            history = self.records.get(key)
            if cursor > self.published.get(key, 0) or (history and cursor < history.cursor):
                return {"saved": False}
            if before and (not history or before != history.head):
                return {"saved": False, "resync": True}
            if not before:
                history = self.records[key] = History()
            history.cursor, history.screen, history.size = cursor, packed, size
            history.clipped |= data.get("clipped") is True
            for chunk in chunks:
                self.serial += 1
                history.pages.append((self.serial, size[0], chunk))
                history.used += len(chunk)
            while history.pages and (history.used + len(packed) > MAX_BYTES or len(history.pages)*PAGE > MAX_LINES):
                history.used -= len(history.pages.popleft()[2])
                history.clipped = True
            return {"saved": True, "before": history.head, "clipped": history.clipped}

    def recent(self, key, size):
        with self.lock:
            history = self.records.get(key)
            if not history or size != history.size:
                return {}
            result = dict(cursor=history.cursor, before=history.head, clipped=history.clipped)
            screen = history.screen
        result["screen"] = zlib.decompress(screen).decode()
        return result

    def older(self, key, before):
        if type(before) is not int or before <= 0:
            raise ValueError()
        with self.lock:
            history = self.records.get(key)
            if history:
                previous = 0
                for number, cols, chunk in history.pages:
                    if number == before:
                        return dict(before=previous, cols=cols, lines=PAGE, text=zlib.decompress(chunk).decode(),
                                    clipped=history.clipped)
                    previous = number
        return {"before": 0, "clipped": True}
