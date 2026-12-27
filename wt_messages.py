"""Local per-WT submissions, attachments and verified agent replies."""

from contextlib import contextmanager
import hashlib
from pathlib import Path
import re
import sqlite3
import time
import unicodedata

from wt_images import image_refs, local_image, render_image, reveal_image


SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    window TEXT NOT NULL, label TEXT NOT NULL, title TEXT NOT NULL,
    body TEXT NOT NULL, status TEXT NOT NULL, created INTEGER NOT NULL,
    favorite INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS by_window ON messages(window, id);
CREATE INDEX IF NOT EXISTS by_window_time ON messages(window,created,id);
CREATE INDEX IF NOT EXISTS by_time ON messages(created, id);
CREATE TABLE IF NOT EXISTS terminal_outbox (
    message INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE, runtime TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS terminal_inputs (
    event TEXT PRIMARY KEY, turn TEXT NOT NULL, agent TEXT NOT NULL,
    message INTEGER UNIQUE REFERENCES messages(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS by_terminal_turn ON terminal_inputs(turn);
CREATE TABLE IF NOT EXISTS images (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    path TEXT NOT NULL, digest BLOB NOT NULL, thumbnail BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS by_message ON images(message);
CREATE TABLE IF NOT EXISTS drafts (
    window TEXT PRIMARY KEY, body TEXT NOT NULL, caret TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS responses (
    turn TEXT PRIMARY KEY, agent TEXT NOT NULL, body TEXT NOT NULL, created INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS response_links (
    message INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
    turn TEXT NOT NULL REFERENCES responses(turn)
);
CREATE INDEX IF NOT EXISTS by_turn ON response_links(turn);
CREATE TABLE IF NOT EXISTS response_images (
    id INTEGER PRIMARY KEY AUTOINCREMENT, turn TEXT NOT NULL REFERENCES responses(turn) ON DELETE CASCADE,
    path TEXT NOT NULL, digest BLOB NOT NULL, thumbnail BLOB NOT NULL
);
CREATE TRIGGER IF NOT EXISTS prune_response AFTER DELETE ON response_links
BEGIN
    DELETE FROM responses WHERE turn=OLD.turn AND NOT EXISTS
        (SELECT 1 FROM response_links WHERE turn=OLD.turn);
END;
"""


def digest(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def search_matcher(query):
    """All terms may occur in different fields. Punctuation-only searches stay literal."""
    def normalize(value):
        return unicodedata.normalize("NFKC", value).casefold()

    separators = re.compile(r"[\s._/\\·-]+")
    terms = set(normalize(query).split())

    def matches(*fields):
        text = normalize("\0".join(value for value in fields if value))
        missing = [term for term in terms if term not in text]
        if not missing:
            return True
        compact = separators.sub("", text)
        return all((token := separators.sub("", term)) and token.isalnum() and token in compact
                   for term in missing)

    return matches


class MessageHistory:
    def __init__(self, root):
        self.database = Path(root) / "data" / "messages.db"

    @contextmanager
    def connection(self):
        self.database.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.database, timeout=3)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("PRAGMA secure_delete = ON")
            db.executescript(SCHEMA)
            with db:
                yield db
        finally:
            db.close()

    def record(self, target, text, status, *, embedded_at=None):
        if status not in ("sent", "failed", "uncertain") or not text.strip():
            raise ValueError("Invalid submission")
        created = time.time_ns() // 1_000_000
        attachments = self.attachments(text)
        with self.connection() as db:
            if embedded_at:
                db.execute("BEGIN IMMEDIATE")
                found = db.execute("SELECT m.id FROM messages m JOIN terminal_inputs i ON i.message=m.id "
                                   "WHERE window=? AND body=? AND created>=? ORDER BY created DESC LIMIT 1",
                                   (target["id"],text,embedded_at)).fetchone()
                mid = found[0] if found else self.insert(db,target,text,status,embedded_at,attachments)
                if not found:
                    db.execute("INSERT INTO terminal_outbox VALUES(?,?)",(mid,target["embeddedId"]))
            else:
                mid = self.insert(db, target, text, status, created, attachments)
            if status == "sent":
                db.execute("DELETE FROM drafts WHERE window=? AND body=?", (target["id"], text))
            return mid

    @staticmethod
    def attachments(text):
        attachments = []
        for path in dict.fromkeys(path for _, _, path in image_refs(text)):
            try:
                thumb = render_image(path)
                attachments.append((path, digest(path), thumb))
            except (OSError, ValueError):
                continue  # Keep the literal text even for an unavailable image.
        return attachments

    @staticmethod
    def insert(db, target, text, status, created, attachments):
        mid = db.execute(
            "INSERT INTO messages(window,label,title,body,status,created) VALUES(?,?,?,?,?,?)",
            (target["id"], target.get("alias", ""), target.get("title", ""), text, status, created)
        ).lastrowid
        db.executemany("INSERT INTO images(message,path,digest,thumbnail) VALUES(?,?,?,?)",
                       ((mid, *data) for data in attachments))
        return mid

    def import_terminal(self, row, agent, prompts, answers):
        # A deleted input keeps only its event hash. Replaying the transcript
        # must not restore deleted messages or change drafts and favorites.
        added = 0
        links = {}
        with self.connection() as db:
            for event, turn, body, at in prompts:
                if db.execute("SELECT 1 FROM terminal_inputs WHERE event=?", (event,)).fetchone():
                    continue
                attachments = self.attachments(body)
                with db:
                    if not db.execute("INSERT OR IGNORE INTO terminal_inputs(event,turn,agent) VALUES(?,?,?)",
                                      (event, turn, agent)).rowcount:
                        continue
                    prior = db.execute("SELECT m.id FROM terminal_outbox o JOIN messages m ON m.id=o.message "
                                       "WHERE m.window=? AND o.runtime=? AND m.body=? AND m.created BETWEEN ? AND ? "
                                       "ORDER BY m.id LIMIT 1", (row["id"], row.get("embeddedId"), body, at-30000, at)).fetchone()
                    if prior:
                        mid = prior[0]
                        db.execute("DELETE FROM terminal_outbox WHERE message=?", (mid,))
                        db.execute("UPDATE messages SET status='sent' WHERE id=?", (mid,))
                    else:
                        mid = self.insert(db, row, body, "sent", at, attachments)
                    db.execute("UPDATE terminal_inputs SET message=? WHERE event=?", (mid, event))
                    added += 1
            for turn, (body, at) in answers.items():
                for mid, in db.execute(
                    "SELECT t.message FROM terminal_inputs t JOIN messages m ON m.id=t.message "
                    "LEFT JOIN response_links l ON t.message=l.message "
                    "WHERE t.turn=? AND m.window=? AND l.message IS NULL AND m.created<=?",
                    (turn, row["id"], at + 1000)):
                    links[mid] = (turn, agent, body, at)
        return added, links

    def draft_ids(self):
        if not self.database.exists():
            return set()
        with self.connection() as db:
            return {row[0] for row in db.execute("SELECT window FROM drafts")}

    def draft(self, identifier):
        if self.database.exists():
            with self.connection() as db:
                row = db.execute("SELECT body,caret FROM drafts WHERE window=?", (identifier,)).fetchone()
                if row:
                    return tuple(row)
        return "", "1.0"

    def conversations(self, unseen):
        if not self.database.exists():
            return []
        with self.connection() as db:
            items = [dict(row) for row in db.execute("""
                SELECT m.id, m.window, m.label, m.title, m.status, m.created, substr(m.body,1,120) AS snippet,
                       r.created AS replied, substr(r.body,1,120) AS answer, coalesce(r.agent,t.agent) AS agent
                FROM messages m LEFT JOIN response_links l ON m.id=l.message
                LEFT JOIN responses r ON l.turn=r.turn LEFT JOIN terminal_inputs t ON t.message=m.id
                WHERE m.id=(SELECT id FROM messages WHERE window=m.window ORDER BY created DESC,id DESC LIMIT 1)
                ORDER BY m.created DESC,m.id DESC
            """)]
            for item in items:
                window = item["window"]
                if window in unseen:
                    item["unread"] = max(1, db.execute("""
                        SELECT count(DISTINCT l.turn) FROM messages m
                        JOIN response_links l ON l.message=m.id JOIN responses r ON l.turn=r.turn
                        WHERE m.window=? AND r.created>?
                    """, (window, unseen[window])).fetchone()[0])
            return items

    @staticmethod
    def revision(text):
        return hashlib.sha256(text.encode()).hexdigest()

    def save_draft(self, identifier, text, caret="1.0", *, expected=None):
        if not text and expected is None and not self.database.exists():
            return
        with self.connection() as db:
            if expected is not None:
                db.execute("BEGIN IMMEDIATE")
                previous = db.execute("SELECT body FROM drafts WHERE window=?", (identifier,)).fetchone()
                if self.revision(previous[0] if previous else "") != expected:
                    raise ValueError("Draft changed")

            if text:
                db.execute("INSERT OR REPLACE INTO drafts(window,body,caret) VALUES(?,?,?)",
                           (identifier, text, caret))
            else:
                db.execute("DELETE FROM drafts WHERE window=?", (identifier,))

    def counts(self):
        if not self.database.exists():
            return {}
        with self.connection() as db:
            return dict(db.execute("SELECT window, count(*) FROM messages GROUP BY window"))

    def pending(self):
        if not self.database.exists():
            return []
        with self.connection() as db:
            return db.execute("SELECT id,window,body,created FROM messages WHERE status!='failed' "
                              "AND NOT EXISTS (SELECT 1 FROM terminal_inputs WHERE message=messages.id) "
                              "AND NOT EXISTS (SELECT 1 FROM response_links WHERE message=messages.id)").fetchall()

    def attach(self, window, matches, pictures):
        changed = 0
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            for mid, (turn, agent, text, at) in matches.items():
                # The user may have deleted the message while a large transcript was parsed.
                if not db.execute("SELECT 1 FROM messages WHERE id=? AND window=? AND status!='failed' "
                                  "AND NOT EXISTS (SELECT 1 FROM response_links WHERE message=?)",
                                  (mid, window, mid)).fetchone():
                    continue
                if db.execute("SELECT 1 FROM response_links l JOIN messages m ON m.id=l.message "
                              "WHERE l.turn=? AND m.window!=?", (turn, window)).fetchone():
                    continue
                added = db.execute("INSERT OR IGNORE INTO responses VALUES(?,?,?,?)", (turn, agent, text, at))
                if added.rowcount:
                    db.executemany("INSERT INTO response_images(turn,path,digest,thumbnail) VALUES(?,?,?,?)",
                                   ((turn, *p) for p in pictures.get(turn, ())))
                db.execute("INSERT INTO response_links VALUES(?,?)", (mid, turn))
                changed += 1
        return changed

    def search(self, window="", query="", mode="all", before=0, limit=30, names=None, *,
               agent="", since=0, agents=None, summary=False, inclusive=False, active_turns=None):
        conditions, values = [], []
        if window:
            conditions.append("m.window=?")
            values.append(window)
        if since:
            conditions.append("m.created>=?")
            values.append(since)
        if agent:
            conditions.append("coalesce(r.agent, t.agent, window_agent(m.window))=?")
            values.append(agent)
        if mode == "favorites":
            conditions.append("favorite=1")
        if mode == "images":
            conditions.append("(EXISTS (SELECT 1 FROM images WHERE message=m.id) OR "
                              "EXISTS (SELECT 1 FROM response_images i WHERE i.turn=l.turn))")
        if mode == "replies":
            conditions.append("l.turn IS NOT NULL")
        if mode == "unlinked":
            conditions.append("l.turn IS NULL AND m.status!='failed'")
        if mode == "attention":
            conditions.append("status!='sent'")
        if query.strip():
            conditions.append("matches_query(m.body,m.label,m.title,live_name(m.window),r.body)")
        source = " FROM messages m LEFT JOIN response_links l ON l.message=m.id"
        if agent:
            source += " LEFT JOIN terminal_inputs t ON t.message=m.id"
        if agent or query.strip():
            source += " LEFT JOIN responses r ON r.turn=l.turn"
        source += " WHERE " + " AND ".join(conditions or ["1"])
        result = {}
        with self.connection() as db:
            db.create_function("live_name", 1, lambda key: (names or {}).get(key, ""))
            db.create_function("window_agent", 1, lambda key: (agents or {}).get(key, ""))
            db.create_function("matches_query", 5, search_matcher(query))
            db.execute("BEGIN")
            if summary:
                result["counts"] = dict(db.execute(
                    "SELECT count(*) AS messages, count(DISTINCT l.turn) AS replies, "
                    "count(DISTINCT m.window) AS windows" + source, values).fetchone())
                result["windows"] = [dict(row) for row in db.execute(
                    "SELECT window AS id,label,title FROM messages WHERE id IN "
                    "(SELECT max(id) FROM messages GROUP BY window) ORDER BY id DESC")]
            if before:
                cursor = db.execute("SELECT created FROM messages WHERE id=?", (before,)).fetchone()
                if cursor:
                    source += " AND (m.created,m.id)<=(?,?)" if inclusive else " AND (m.created,m.id)<(?,?)"
                    values.extend((cursor[0],before))
                else:
                    source += " AND m.id<?"
                    values.append(before)
            rows = db.execute("SELECT m.*,l.turn, (SELECT turn FROM terminal_inputs WHERE message=m.id) AS terminal_turn" + source + " ORDER BY m.created DESC,m.id DESC LIMIT ?",
                              (*values, limit + 1)).fetchall()
            items = []
            for row in rows[:limit]:
                images = [dict(item) for item in db.execute(
                    "SELECT id,path FROM images WHERE message=? ORDER BY id", (row["id"],))]
                item = dict(row, images=images)
                terminal_turn = item.pop("terminal_turn")
                if terminal_turn and not row["turn"] and (active_turns or {}).get(row["window"]) == terminal_turn:
                    item["matchState"] = "waiting"
                turn = item.pop("turn")
                if turn:
                    reply = db.execute("SELECT turn,agent,body,created FROM responses WHERE turn=?", (turn,)).fetchone()
                    if reply:
                        pictures = [dict(pic, reply=True) for pic in db.execute(
                            "SELECT id,path FROM response_images WHERE turn=? ORDER BY id", (turn,))]
                        item["reply"] = dict(reply, images=pictures)
                items.append(item)
        return dict(result, items=items, more=len(rows) > limit)

    def change(self, mid, favorite=None):
        with self.connection() as db:
            if favorite is None:
                sql, params = "DELETE FROM messages WHERE id=? RETURNING window", (mid,)
            else:
                sql, params = "UPDATE messages SET favorite=? WHERE id=? RETURNING window", (favorite, mid)
            row = db.execute(sql, params).fetchone()
            if not row:
                raise LookupError
            return row["window"]

    def quote(self, mid, reply=False):
        with self.connection() as db:
            if reply:
                row = db.execute("SELECT body FROM responses JOIN response_links USING(turn) WHERE message=?",
                                 (mid,)).fetchone()
                if not row:
                    raise LookupError
                return row["body"]
            row = db.execute("SELECT body FROM messages WHERE id=?", (mid,)).fetchone()
            if not row:
                raise LookupError
            for image in db.execute("SELECT path,digest FROM images WHERE message=?", (mid,)):
                if not local_image(image["path"]) or digest(image["path"]) != image["digest"]:
                    raise OSError("Image changed")
            return row["body"]

    def image(self, image_id, operation, reply=False):
        with self.connection() as db:
            table = "response_images" if reply else "images"
            row = db.execute(f"SELECT * FROM {table} WHERE id=?", (image_id,)).fetchone()
        if not row:
            raise LookupError
        if operation == "thumbnail":
            return row["thumbnail"], "image/png"
        path = Path(row["path"])
        if not local_image(path):
            raise OSError("Image unavailable")
        raw = path.read_bytes()
        if hashlib.sha256(raw).digest() != row["digest"]:
            raise OSError("Image changed")
        if operation == "reveal":
            reveal_image(path)
            return {}
        for header, mime in ((b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpeg"),
                             (b"GIF8", "gif"), (b"BM", "bmp")):
            if raw.startswith(header):
                return raw, "image/" + mime
        return render_image(path, 8192, 8192), "image/png"
