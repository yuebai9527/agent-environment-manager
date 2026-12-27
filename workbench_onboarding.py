"""Local, read-only discovery. Never execute shell commands supplied by a profile or handoff."""
import argparse
import json
import os
import re
import shutil
import sqlite3
import tempfile
from pathlib import Path

from agent_windows import session_id
from wt_sessions import contained, readonly

COMMANDS = {"codex": "codex", "claude": "claude", "antigravity": "agy", "gemini": "gemini"}
HANDOFF = ".proxy-manager-handoff.json"


def has_handoff(root):
    return (root / HANDOFF).is_file()


def read_handoff(root):
    path = root / HANDOFF
    try:
        if not path.is_file() or path.stat().st_size > 16384:
            return {}
        data = json.loads(path.read_text("utf-8-sig"))
        if not isinstance(data, dict) or data.get("agent") not in COMMANDS:
            return {}
        result = {"agent": data["agent"], "sid": session_id(data.get("sid"))}
        for key in ("home", "cwd"):
            value = data.get(key, "")
            if isinstance(value, str) and re.match(r"^[A-Za-z]:[\\/]", value) and Path(value).is_dir():
                result[key] = str(Path(value).resolve())
        return result
    except (ValueError, TypeError, OSError):
        return {}


def handoff_cli():
    parser = argparse.ArgumentParser(description="Suggest an existing local profile to the setup guide. No launch.")
    parser.add_argument("--agent", required=True, choices=COMMANDS)
    parser.add_argument("--home", type=Path)
    parser.add_argument("--cwd", type=Path, default=Path.cwd())
    parser.add_argument("--sid", default="")
    args = parser.parse_args()
    data = {"agent": args.agent, "sid": session_id(args.sid)}
    if args.sid and not data["sid"]:
        parser.error("Use a valid session UUID or omit --sid")
    for key in ("home", "cwd"):
        value = getattr(args, key)
        if value:
            if not value.is_dir() or not re.match(r"^[A-Za-z]:[\\/]", str(value.resolve())):
                parser.error("Choose an existing local directory")
            data[key] = str(value.resolve())
    root = Path(__file__).resolve().parent
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=root, delete=False) as out:
        json.dump(data, out)
    os.replace(out.name, root / HANDOFF)
    print("Suggestion prepared. Open the setup guide to confirm.")


def installed(agent):
    command = COMMANDS.get(agent)
    if not command:
        return False
    if agent == "antigravity" and (Path(os.environ.get("LOCALAPPDATA", "")) / "agy/bin/agy.exe").is_file():
        return True
    return bool(shutil.which(command) or shutil.which(command + ".ps1"))


def discover(manager, invalid_profile):
    home = Path.home()
    suggestion = read_handoff(manager.root)
    paths = [home / ".codex", home / ".claude", home / ".gemini"]
    for name in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "GEMINI_CLI_HOME"):
        path = os.environ.get(name)
        if path and re.match(r"^[A-Za-z]:[\\/]", path):
            paths.append(Path(path))
    if suggestion.get("home"):
        paths.insert(0, Path(suggestion["home"]))
    items = {}
    for path in paths:
        if not path.is_dir():
            continue
        try:
            agent, folder = manager.detect_agent_environment(str(path))
        except (ValueError, OSError, RuntimeError, invalid_profile):
            continue
        info = manager.agent_environment(agent, str(folder), "")
        items[info["id"]] = info
    return {"profiles": list(items.values()), "installed": {a: installed(a) for a in COMMANDS},
            "handoff": suggestion}


def session_info(agent, path):
    """Only inspect the beginning of a transcript. Ignore assistant replies and tool output."""
    if agent == "antigravity":
        with readonly(path) as db:
            db.row_factory = sqlite3.Row
            row = db.execute("SELECT * FROM trajectory_meta WHERE cascade_id=? LIMIT 1", (path.stem,)).fetchone()
            if row:
                fields = dict(row)
                return path.stem, fields.get("cwd", ""), fields.get("title", "")
        return None
    sid = cwd = title = ""
    with path.open("rb") as stream:
        for line in stream.read(256 * 1024).splitlines()[:64]:
            try:
                obj = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            if not isinstance(obj, dict):
                continue
            if agent == "codex":
                payload = obj.get("payload")
                if not isinstance(payload, dict):
                    continue
                if obj.get("type") == "session_meta":
                    sid, cwd = payload.get("id"), payload.get("cwd")
                if obj.get("type") == "event_msg" and payload.get("type") == "user_message":
                    title = payload.get("message")
            elif agent == "claude":
                if obj.get("isSidechain"):
                    return None
                if obj.get("sessionId") == path.stem:
                    sid, cwd = path.stem, obj.get("cwd") or cwd
                if obj.get("type") == "user" and isinstance(obj.get("message"), dict):
                    title = obj["message"].get("content")
            if sid and cwd and isinstance(title, str) and title:
                break
    if session_id(sid) and path.stem.endswith(sid):
        return sid, cwd, title


def sessions(agent, home):
    """Bound I/O for large accounts. No filesystem-wide search, no credentials."""
    base = Path(home).resolve() if home else (Path.home() / ".gemini/antigravity-cli").resolve()
    rows = {}

    def add(sid, cwd, title, updated):
        sid = session_id(sid)
        if not sid or sid in rows:
            return
        cwd = cwd.removeprefix("\\\\?\\") if isinstance(cwd, str) else ""
        if not re.match(r"^[A-Za-z]:[\\/]", cwd):
            cwd = ""
        title = " ".join(title.split())[:100] if isinstance(title, str) else ""
        rows[sid] = {"sid": sid, "cwd": cwd, "title": title or sid, "updated": int(updated)}

    if agent == "codex":
        for path in sorted(base.glob("state_*.sqlite"), reverse=True):
            if not contained(base, path):
                continue
            try:
                with readonly(path) as db:
                    columns = {r[1] for r in db.execute("PRAGMA table_info(threads)")}
                    active = "WHERE archived=0" if "archived" in columns else ""
                    for sid, cwd, title, stamp in db.execute(
                            f"SELECT id,cwd,title,updated_at FROM threads {active} ORDER BY updated_at DESC LIMIT 150"):
                        if isinstance(stamp, (float, int)):
                            add(sid, cwd, title, stamp * 1000 if stamp < 10**11 else stamp)
                if rows:
                    break
            except (ValueError, sqlite3.Error, OSError):
                continue
    patterns = {"claude": "projects/*/*.jsonl", "codex": "sessions/*/*/*/*.jsonl",
                "antigravity": "conversations/*.db"}
    if agent in patterns and not rows:
        files = []
        for path in base.glob(patterns[agent]):
            try:
                if contained(base, path):
                    files.append((path.stat().st_mtime_ns // 1_000_000, path))
            except OSError:
                continue
        for stamp, path in sorted(files, reverse=True)[:150]:
            try:
                info = session_info(agent, path)
                if info:
                    add(*info, stamp)
            except (ValueError, sqlite3.Error, OSError, RecursionError):
                continue
    return list(rows.values())


# Return only the matching CLI process status. Never send command lines to the browser.
def activity(agent, sid, powershell):
    if agent not in COMMANDS or not session_id(sid):
        return "unknown"
    script = r"""
$ErrorActionPreference='Stop'
$cli='__CLI__'
$state='free'
$pattern='(?i)(?:^|[\\/\s"])'+$cli+'(?:\.(?:cmd|exe|js|mjs|ps1))?(?:["\s]|$)'
foreach ($p in Get-CimInstance Win32_Process -Filter ("Name='"+$cli+".exe' OR Name='node.exe'")) {
  if ($p.Name -eq 'node.exe' -and $p.CommandLine -notmatch $pattern) { continue }
  if ($p.CommandLine -match '__SID__') { $state='active'; break }
  if ($p.CommandLine -notmatch '(?:--resume|-r|resume)[ =]+["'']?[0-9a-f]{8}-[0-9a-f-]{27}') { $state='unknown' }
}
$state
"""
    return powershell(script.replace("__CLI__", COMMANDS[agent]).replace("__SID__", session_id(sid)), 6).strip()


if __name__ == "__main__":
    handoff_cli()
