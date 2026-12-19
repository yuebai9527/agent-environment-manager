"""Install and handle local reply-complete hooks for managed terminals."""

import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time


def hook_configuration(agent, home):
    if agent == "antigravity":
        return Path(os.environ.get("USERPROFILE", Path.home())) / ".gemini" / "config" / "hooks.json", "Stop"
    if not home or not Path(home).is_absolute():
        return None, None
    profile = Path(home)
    if agent == "codex":
        return profile / "hooks.json", "Stop"
    if agent == "claude":
        return profile / "settings.json", "Stop"
    if agent == "gemini":
        return profile / ".gemini" / "settings.json", "AfterAgent"
    return None, None


def install_reply_hook(agent, home, write):
    path, event = hook_configuration(agent, home)
    if path is None:
        return False
    script = Path(__file__).resolve().with_name("agent-reply-hook.ps1").as_posix()
    command = f'powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{script}" {agent}'
    try:
        data = json.loads(path.read_text("utf-8-sig")) if path.exists() else {}
        if not isinstance(data, dict):
            return False
        hook_key = "AgentEnvironmentManagerReply" if agent == "antigravity" else "hooks"
        hooks = data.setdefault(hook_key, {})
        if not isinstance(hooks, dict):
            return False
        entries = hooks.setdefault(event, [])
        if not isinstance(entries, list):
            return False
        if agent == "antigravity":
            handler = {"command": command, "timeout": 3}
            if any(isinstance(item, dict) and item.get("command") == command for item in entries):
                return True
            entries.append(handler)
        else:
            for item in entries:
                if isinstance(item, dict) and isinstance(item.get("hooks"), list) and any(
                        isinstance(hook, dict) and hook.get("command") == command for hook in item["hooks"]):
                    return True
            handler = {"type": "command", "command": command, "timeout": 3000 if agent == "gemini" else 3}
            if agent == "gemini":
                handler["name"] = "Agent Environment Manager reply"
            entries.append({"hooks": [handler]})
        path.parent.mkdir(parents=True, exist_ok=True)
        write(path, (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        return True
    except (OSError, ValueError):
        return False


def record_reply(agent, checkpoint, payload):
    if (not checkpoint.is_absolute() or not re.fullmatch(r"\.proxy-manager-window-[0-9a-f]{32}\.json", checkpoint.name)
            or not checkpoint.is_file() or not isinstance(payload, dict)):
        return
    expected_event = {"codex": "Stop", "claude": "Stop", "gemini": "AfterAgent", "antigravity": "Stop"}.get(agent)
    reported_event = payload.get("hook_event_name", payload.get("hookEventName"))
    if not expected_event or (reported_event and reported_event != expected_event):
        return
    if agent == "antigravity":
        if not payload.get("fullyIdle") or payload.get("terminationReason") in ("ERROR", "USER_CANCELED"):
            return
        if payload.get("conversationId") and payload.get("rootConversationId") not in (None, payload["conversationId"]):
            return
    elif payload.get("stop_hook_active"):
        return
    event = checkpoint.with_suffix(".reply.json")
    pending = None
    try:
        turn = payload.get("turn_id")
        turn = turn[:100] if isinstance(turn, str) else ""
        session = (payload.get("session_id") or payload.get("sessionId") or payload.get("thread_id")
                   or payload.get("conversationId"))
        if not isinstance(session, str) or not re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", session):
            session = ""
        if turn and event.is_file():
            previous = json.loads(event.read_text("utf-8"))
            if isinstance(previous, dict) and previous.get("turn") == turn:
                return
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False, dir=event.parent,
                                         prefix=".proxy-manager-reply-") as stream:
            pending = Path(stream.name)
            json.dump({"at": time.time_ns() // 1_000_000, "turn": turn, "agent": agent, "session": session}, stream)
        os.replace(pending, event)
    except (OSError, ValueError):
        if pending:
            pending.unlink(missing_ok=True)


def write_config(path, data):
    pending = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".reply-hook-", delete=False) as stream:
            pending = Path(stream.name)
            stream.write(data)
        os.replace(pending, path)
    finally:
        if pending:
            pending.unlink(missing_ok=True)


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--install":
        raise SystemExit(0 if install_reply_hook(sys.argv[2], sys.argv[3], write_config) else 1)
    checkpoint = os.environ.get("PROXY_DESK_AGENT_WINDOW_STATE")
    if checkpoint and len(sys.argv) == 2 and sys.stdin:
        try:
            record_reply(sys.argv[1], Path(checkpoint), json.load(sys.stdin.buffer))
        except (ValueError, OSError):
            pass
    if sys.stdout:
        print("{}")
