"""Local workbench snapshots. Proxy settings and Agent credentials stay separate."""
from contextlib import closing
from datetime import datetime
import hashlib
import json
import re
import sqlite3
import uuid

FILES = ("agent-environments.json", "node-display.json")
ARCHIVE = "records.json"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def listing(root):
    for file in (root / "data" / "snapshots").glob("*/summary.json"):
        try:
            doc = json.loads(file.read_text("utf8"))
            if re.fullmatch(r"desk-[a-f0-9]{32}", file.parent.name):
                yield {"id":file.parent.name, "created":doc["created"], "label":"workbench-data"}
        except (OSError, ValueError, KeyError, TypeError):
            continue


def snapshot(manager, write):
    tracker = manager.agent_windows
    folder = manager.root / "data" / "snapshots" / ("desk-" + uuid.uuid4().hex)
    folder.mkdir(parents=True)
    data = {}
    for name in FILES:
        src = manager.root / name
        data[name] = json.loads(src.read_text("utf8")) if src.is_file() else None
    # Store identities and avatars, never reuse a Windows handle or a live host token.
    data["records"] = []
    for item in tracker.managed.values():
        row = {k:v for k,v in item.items() if k not in ("embeddedId","embeddedStarted","embeddedSession",
                                                        "stateToken","replySession","work","replyAt","replySeenAt")}
        data["records"].append(dict(row, closed=True, hwnd=0))
    write(folder / ARCHIVE, json.dumps(data, ensure_ascii=False).encode())
    with manager.history.connection() as db, closing(sqlite3.connect(folder / "history.db")) as copy:
        db.backup(copy)
        count = copy.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    doc = {"created":datetime.now().isoformat(timespec="microseconds"),"records":len(data["records"]),
           "profiles":len((data[FILES[0]] or {}).get("environments", {})),"messages":count,
           "hashes":{name:digest(folder/name) for name in (ARCHIVE,"history.db")}}
    write(folder / "summary.json", json.dumps(doc).encode())
    return folder.name


def read(root, key):
    if not isinstance(key,str) or not re.fullmatch(r"desk-[a-f0-9]{32}",key):
        raise ValueError("Invalid snapshot")
    folder = root / "data" / "snapshots" / key
    if folder.resolve() != folder:
        raise ValueError("Unexpected location")
    meta = json.loads((folder / "summary.json").read_text("utf8"))
    for name in (ARCHIVE,"history.db"):
        if digest(folder / name) != meta["hashes"][name]:
            raise ValueError("Snapshot contents have changed")
    data = json.loads((folder / ARCHIVE).read_text("utf8"))
    if any(not r.get("closed") or r.get("hwnd") or r.get("embeddedId") or
           not re.fullmatch("[a-f0-9]{32}",r["id"]) for r in data["records"]):
        raise ValueError("Invalid records")
    return folder, data, meta


def install(manager, source, write):
    folder, data, _ = source
    tracker = manager.agent_windows
    with closing(sqlite3.connect((folder/"history.db").as_uri()+"?mode=ro",uri=True)) as db:
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("Invalid history")
        with manager.history.connection() as destination:
            db.backup(destination)
    for name in FILES:
        value = data[name]
        if value is None:
            (manager.root / name).unlink(missing_ok=True)
        else:
            write(manager.root / name,json.dumps(value,ensure_ascii=False,indent=2).encode())
    manager.node_display_cache = None
    tracker.save_registry(data["records"])
    tracker.managed = {r["id"]:r for r in data["records"]}
    tracker.publish([])
    tracker.wake()
    manager.refresh_draft_flags()
    manager.refresh_message_counts()
