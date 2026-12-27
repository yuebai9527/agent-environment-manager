"""Shared restart checks for the dashboard and the independent watchdog."""
import json
import time
from pathlib import Path

from agent_windows import AgentWindows, APPROVAL_TITLE, SPINNER_FRAME, resume_id, session_id
from terminal_host import TerminalClient
from wt_sessions import terminal_outcome
import wt_delivery


def session_phase(tracker, row, session, pending, now):
    key = row["id"]
    embedded = row.get("embeddedId")
    if embedded:
        # Earlier ConPTY hosts only supplied the runtime ID. The registry already
        # records the binding, but an explicit mismatched ID must never be trusted.
        if (not session or session.get("id") != embedded or
                session.get("recordId",key) != key or
                row.get("profile") and session.get("agent") != row["profile"][0]):
            return "unknown"
        if session.get("closed"):
            return ""
        title = session.get("title", "")
        phase = session.get("workState")
        started = session.get("started", 0)
    else:
        desktop = tracker.desktop
        if not desktop or not desktop.owns(row["hwnd"], key):
            return "unknown"
        title = desktop.title(row["hwnd"])
        phase = (row.get("work") or {}).get("state")
        started = row["started"]
    if APPROVAL_TITLE.search(title) or phase == "attention":
        return "attention"
    if phase in ("working", "unknown"):
        return phase
    if SPINNER_FRAME.search(title) or key in pending or now - started < 4000:
        return "working"
    profile = row.get("profile")
    if not profile:
        return "unknown"
    agent, home = profile[:2]
    at, actual = tracker.read_reply(dict(row, stateToken=embedded) if embedded else row)
    sid = session_id(actual if at >= started else "") or session_id(row.get("embeddedSession")) or resume_id(agent, row.get("arguments", ""))
    # A verified empty shell is idle, even after an interrupted CLI exits.
    programs = wt_delivery.process_index()
    if embedded:
        cmd = session.get("commandPid")
        shells = [pid for pid, item in programs.items() if cmd and item["ParentProcessId"] == cmd
                  and item["Name"].lower() in ("powershell.exe", "pwsh.exe")]
        shell = shells[0] if len(shells) == 1 else None
    else:
        _, shell = wt_delivery.console_owner(desktop, row["hwnd"])
    if shell in programs and not any(p["ParentProcessId"] == shell for p in programs.values()):
        return ""
    if sid and terminal_outcome(agent, home, sid, 0, latest=True) in ("done", "idle"):
        return ""
    return "unknown"


def blockers(tracker, client, pending=()):
    """Fail closed if a host, a tracked window or its current turn cannot be verified."""
    try:
        with tracker.condition:
            records = {key: row.copy() for key, row in tracker.managed.items()}
            busy = set(tracker.pending) | set(tracker.delivering)
        live = client.call({"operation":"poll", "wait":False})["sessions"] if client.active() else []
        sessions = {s["id"]: s for s in live}
        result = []
        now = time.time_ns() // 1_000_000
        for key, row in records.items():
            if not row.get("embeddedId") and row.get("closed"):
                continue
            session = sessions.pop(row.get("embeddedId"), None)
            try:
                reason = session_phase(tracker, row, session, pending, now)
            except Exception:
                reason = "unknown"
            if reason:
                result.append({"id":key, "label":row.get("alias") or row.get("title") or key[:8], "phase":reason})
        for session in sessions.values():
            if not session.get("closed"):
                busy.add(session["id"])
        result.extend({"id":key, "label":key[:8], "phase":"unknown"} for key in busy)
        return result
    except Exception:
        return [{"phase":"unknown","label":"Agent"}]


def watchdog_clear(root):
    """Read through the independent PTY host, never through the unresponsive HTTP service."""
    try:
        root = Path(root)
        registry = root / ".proxy-manager-agent-windows.json"
        tracker = AgentWindows(registry, lambda *_: None, lambda *_: {})
        if registry.exists() and len(json.loads(registry.read_text("utf8"))) != len(tracker.managed):
            return False
        return not blockers(tracker, TerminalClient(root))
    except Exception:
        return False
