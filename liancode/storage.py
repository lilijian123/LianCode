import json
import os
import re
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path


def memory_terms(text):
    words = re.findall(r"[\u3400-\u9fff]+|[^\W\u3400-\u9fff]+", text.casefold())
    tokens = []
    for word in words:
        if "\u3400" <= word[0] <= "\u9fff" and len(word) > 1:
            tokens.extend(word[index:index + 2] for index in range(len(word) - 1))
        else:
            tokens.append(word)
    return tokens


class Store:
    def __init__(self, path: Path):
        self.path = path
        self.event_changed = lambda task: None
        self._setting_stamps = {}
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS tasks (
                    id INTEGER PRIMARY KEY, project TEXT, title TEXT
                );
                CREATE TABLE IF NOT EXISTS runs (
                    id INTEGER PRIMARY KEY, task INTEGER, connection TEXT, status TEXT
                );
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY, task INTEGER, body TEXT
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY, task INTEGER, run INTEGER, kind TEXT, body TEXT,
                    time TEXT DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS settings (
                    category TEXT, name TEXT, body TEXT, PRIMARY KEY(category, name)
                );
                CREATE INDEX IF NOT EXISTS messages_task_id ON messages(task,id);
                CREATE INDEX IF NOT EXISTS events_task_kind ON events(task,kind,id);
                CREATE INDEX IF NOT EXISTS events_task_seq ON events(task,id);
                CREATE TABLE IF NOT EXISTS session_submissions (
                    task INTEGER NOT NULL, request_id TEXT NOT NULL, prompt_hash TEXT NOT NULL,
                    PRIMARY KEY(task, request_id)
                );
                CREATE TABLE IF NOT EXISTS tool_batches (
                    run INTEGER PRIMARY KEY, task INTEGER NOT NULL, body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS checkpoints (
                    task INTEGER, through_id INTEGER, summary TEXT,
                    PRIMARY KEY(task, through_id)
                );
                CREATE TABLE IF NOT EXISTS harness_checkpoints (
                    task TEXT PRIMARY KEY, commit_seq INTEGER NOT NULL, body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY, project TEXT NOT NULL, title TEXT NOT NULL,
                    body TEXT NOT NULL, enabled INTEGER NOT NULL, pinned INTEGER NOT NULL,
                    source TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS memories_project ON memories(project,enabled,pinned);
                CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(terms);
            """)
            db.execute("BEGIN IMMEDIATE")
            migrated = db.execute("SELECT 1 FROM settings WHERE category='schema' AND name='memory_v2'").fetchone()
            if not migrated:
                legacy = db.execute("SELECT category,body FROM settings WHERE category LIKE 'memory:%' ORDER BY name")
                for project, body in legacy:
                    item = json.loads(body)
                    if text := item["text"].strip():
                        self._save_memory(db, project.removeprefix("memory:"), None, text.splitlines()[0][:100],
                                          text, item["enabled"], item["enabled"], "旧版记忆")
                db.execute("INSERT INTO settings VALUES('schema','memory_v2','true')")

    def connect(self):
        return sqlite3.connect(self.path, timeout=5.0)

    def _query(self, sql, values=()):
        with closing(self.connect()) as db, db:
            db.row_factory = sqlite3.Row
            cursor = db.execute(sql, values)
            return cursor.fetchall() if cursor.description else cursor.lastrowid

    def new_task(self, project, title):
        return self._query("INSERT INTO tasks(project,title) VALUES(?,?)", (project, title))

    def tasks(self, project):
        return self._query("SELECT id,title FROM tasks WHERE project=? ORDER BY id DESC", (project,))

    def task_catalog(self):
        return [dict(row) for row in self._query("SELECT id,project,title FROM tasks ORDER BY id DESC")]

    def task_details(self, task):
        rows = self._query("SELECT * FROM tasks WHERE id=?", (task,))
        return dict(rows[0]) if rows else None

    def rename_task(self, task, title):
        self._query("UPDATE tasks SET title=? WHERE id=?", (title, task))

    def set_task_project(self, task, project):
        self._query("UPDATE tasks SET project=? WHERE id=?", (project, task))

    def task_connection(self, task):
        rows = self._query("SELECT connection FROM runs WHERE task=? ORDER BY id DESC LIMIT 1", (task,))
        return json.loads(rows[0]["connection"]) if rows else self.settings("branch_connections").get(str(task))

    def branch_task(self, task, anchor, mode, prompt=None):
        details = self.task_details(task)
        records = self.message_records(task)
        index = next((index for index, (key, _) in enumerate(records) if key == anchor), None)
        if index is None:
            raise ValueError("找不到这条消息")
        message = records[index][1]
        if mode == "fork":
            if message["role"] != "assistant":
                raise ValueError("请选择一条助手回复")
            index += 1
            while index < len(records) and records[index][1]["role"] == "tool":
                index += 1
        else:
            if message["role"] != "user" or message.get("origin") in ("steer", "internal"):
                raise ValueError("请选择一条用户消息")
            prompt = message["content"] if mode == "regenerate" else prompt
        connection = self.task_connection(task)
        selected = self.settings("conversation_models").get(str(task))
        with closing(self.connect()) as db, db:
            title = details["title"] + (" · 分支" if mode == "fork" else " · 重发")
            branch = db.execute("INSERT INTO tasks(project,title) VALUES(?,?)", (details["project"], title)).lastrowid
            db.executemany("INSERT INTO messages(task,body) VALUES(?,?)",
                           [(branch, json.dumps(body, ensure_ascii=False)) for _, body in records[:index]])
            if connection:
                db.execute("INSERT INTO settings VALUES('branch_connections',?,?)",
                           (str(branch), json.dumps(connection, ensure_ascii=False)))
            if selected:
                db.execute("INSERT INTO settings VALUES('conversation_models',?,?)", (str(branch), json.dumps(selected)))
        return {"id": branch, "project": details["project"], "title": title}, prompt

    def session_inputs(self, task):
        rows = self._query("SELECT body FROM settings WHERE category='session_inputs' AND name=?", (str(task),))
        return json.loads(rows[0]["body"]) if rows else []

    def apply_steering(self, task):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT body FROM settings WHERE category='session_inputs' AND name=?",
                             (str(task),)).fetchone()
            inputs = json.loads(row[0]) if row else []
            pending = [item for item in inputs if item["kind"] == "steer"]
            if not pending:
                return []
            messages = [{"role": "user", "content": item["prompt"], "origin": "steer"} for item in pending]
            db.executemany("INSERT INTO messages(task,body) VALUES(?,?)",
                           [(task, json.dumps(message, ensure_ascii=False)) for message in messages])
            db.execute("UPDATE settings SET body=? WHERE category='session_inputs' AND name=?",
                       (json.dumps([item for item in inputs if item["kind"] != "steer"], ensure_ascii=False), str(task)))
        return list(zip(pending, messages))

    def projects(self):
        return [row[0] for row in self._query("SELECT DISTINCT project FROM tasks ORDER BY project")]

    def start(self, task, connection):
        return self._query("INSERT INTO runs(task,connection,status) VALUES(?,?,?)",
                           (task, json.dumps(connection, ensure_ascii=False), "运行中"))

    def run_belongs_to_task(self, task, run):
        return bool(self._query("SELECT 1 FROM runs WHERE id=? AND task=?", (run, task)))

    def state(self, task, run, status, detail=""):
        self._query("UPDATE runs SET status=? WHERE id=?", (status, run))
        self.event(task, run, "state", {"status": status, "detail": detail})

    def interrupt_unfinished(self):
        for row in self._query("SELECT id,task FROM runs WHERE status IN ('运行中','等待审批')"):
            self.finish_tool_batch(row["id"])
            self.state(row["task"], row["id"], "已中断")

    def start_tool_batch(self, task, run, message):
        self._query("INSERT INTO tool_batches VALUES(?,?,?)", (run, task, json.dumps([message], ensure_ascii=False)))

    def record_tool_result(self, run, message):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            body = db.execute("SELECT body FROM tool_batches WHERE run=?", (run,)).fetchone()
            batch = json.loads(body[0])
            batch.append(message)
            db.execute("UPDATE tool_batches SET body=? WHERE run=?", (json.dumps(batch, ensure_ascii=False), run))

    def finish_tool_batch(self, run):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            pending = db.execute("SELECT task,body FROM tool_batches WHERE run=?", (run,)).fetchone()
            if pending is None:
                return
            task, body = pending
            batch = json.loads(body)
            for index, call in enumerate(batch[0]["tool_calls"][len(batch) - 1:]):
                content = ("上次执行中断，无法确认此工具是否已产生效果。请先检查当前状态，再决定是否重新执行。"
                           if index == 0 else "上次执行中断，此工具未执行。")
                batch.append({"role": "tool", "tool_call_id": call["id"], "content": content})
            db.executemany("INSERT INTO messages(task,body) VALUES(?,?)",
                           [(task, json.dumps(message, ensure_ascii=False)) for message in batch])
            db.execute("DELETE FROM tool_batches WHERE run=?", (run,))

    def add_message(self, task, message):
        return self._query("INSERT INTO messages(task,body) VALUES(?,?)",
                           (task, json.dumps(message, ensure_ascii=False)))

    def add_messages(self, task, messages):
        with closing(self.connect()) as db, db:
            db.executemany("INSERT INTO messages(task,body) VALUES(?,?)",
                           [(task, json.dumps(message, ensure_ascii=False)) for message in messages])

    def messages(self, task):
        return [body for _, body in self.message_records(task)]

    def message_records(self, task, after=0):
        return [(row["id"], json.loads(row["body"])) for row in self._query(
            "SELECT id,body FROM messages WHERE task=? AND id>? ORDER BY id", (task, after))]

    def last_message_id(self, task):
        return self._query("SELECT COALESCE(MAX(id),0) FROM messages WHERE task=?", (task,))[0][0]

    def checkpoint(self, task):
        rows = self._query("SELECT through_id,summary FROM checkpoints WHERE task=? ORDER BY through_id DESC LIMIT 1",
                           (task,))
        return tuple(rows[0]) if rows else None

    def save_checkpoint(self, task, through_id, summary):
        self._query("INSERT OR REPLACE INTO checkpoints VALUES(?,?,?)", (task, through_id, summary))

    def recent_tool_results(self, task, through_id):
        rows = self._query("""
            SELECT json_extract(body,'$.evidence') AS evidence FROM messages
            WHERE task=? AND id<=? AND evidence IS NOT NULL ORDER BY id DESC LIMIT 12
        """, (task, through_id))
        return [json.loads(row[0]) for row in reversed(rows)]

    def context_correction(self, task, connection, model):
        rows = self._query("""
            SELECT body FROM events WHERE task=? AND kind='context_window' ORDER BY id DESC LIMIT 1
        """, (task,))
        window = json.loads(rows[0][0]) if rows else {}
        if window.get("connection") == connection and window.get("model") == model:
            return window["correction_tokens"]
        return 0

    def save_harness_checkpoint(self, task, project, *, planning=None, decisions=(), worktree=None, lease=None):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT commit_seq FROM harness_checkpoints WHERE task=?", (task,)).fetchone()
            commit_seq = previous[0] + 1 if previous else 1
            event_seq, = db.execute("SELECT COALESCE(MAX(id), 0) FROM events WHERE task=?", (task,)).fetchone()
            recent_tools = []
            events = db.execute("""
                SELECT id,run,body FROM events WHERE task=? AND kind='tool_finished' ORDER BY id DESC LIMIT 12
            """, (task,))
            for event_id, run, encoded in events:
                report = json.loads(encoded)
                recent_tools.append({"event_seq": event_id, "run": run, **{
                    key: report.get(key) for key in ("id", "name", "call_id", "status")
                }})
            unknown_batches = []
            for run, encoded in db.execute("SELECT run,body FROM tool_batches WHERE task=? ORDER BY run", (task,)):
                batch = json.loads(encoded)
                remaining = batch[0]["tool_calls"][len(batch) - 1:]
                if remaining:
                    unknown_batches.append({
                        "run": run, "unknown_call_id": remaining[0]["id"],
                        "unstarted_call_ids": [call["id"] for call in remaining[1:]],
                    })
            snapshot = {
                "task": task, "commit_seq": commit_seq, "event_seq": event_seq,
                "dag": planning.dag_snapshot(db=db) if planning is not None else [],
                "decisions": list(decisions), "worktree": worktree, "lease": lease,
                "recent_tools": recent_tools, "unknown_batches": unknown_batches,
            }
            body = json.dumps(snapshot, ensure_ascii=False, indent=2)
            db.execute("""
                INSERT INTO harness_checkpoints(task,commit_seq,body) VALUES(?,?,?)
                ON CONFLICT(task) DO UPDATE SET commit_seq=excluded.commit_seq, body=excluded.body
            """, (task, commit_seq, body))

        # The project file is a mirror of the committed SQLite snapshot.
        mirror = Path(project) / ".harness" / "checkpoints" / f"{task}.json"
        mirror.parent.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=mirror.parent, delete=False)
        try:
            with temporary:
                temporary.write(body + "\n")
                temporary.flush()
                os.fsync(temporary.fileno())
            Path(temporary.name).replace(mirror)
        finally:
            Path(temporary.name).unlink(missing_ok=True)
        return json.loads(body)

    def harness_checkpoint(self, task, *, db=None):
        sql = "SELECT body FROM harness_checkpoints WHERE task=?"
        rows = self._query(sql, (task,)) if db is None else db.execute(sql, (task,))
        return next((json.loads(body) for (body,) in rows), None)

    def memories(self, project):
        return self._query("SELECT * FROM memories WHERE project=? ORDER BY pinned DESC,id DESC", (project,))

    def search_memory(self, project, query, limit=8):
        tokens = list(dict.fromkeys(memory_terms(query)))[:64]
        if not tokens:
            return []
        matches = " OR ".join('"' + token + '"' for token in tokens)
        return self._query("""
            SELECT memories.* FROM memory_fts JOIN memories ON memory_fts.rowid=memories.id
            WHERE memory_fts MATCH ? AND project=? AND enabled=1 ORDER BY bm25(memory_fts),id DESC LIMIT ?
            """, (matches, project, limit))

    def pinned_memory(self, project, limit=8):
        return self._query("SELECT * FROM memories WHERE project=? AND enabled=1 AND pinned=1 ORDER BY id DESC LIMIT ?",
                           (project, limit))

    def save_memory(self, project, key, title, body, enabled, pinned, source="手动"):
        with closing(self.connect()) as db, db:
            return self._save_memory(db, project, key, title, body, enabled, pinned, source)

    @staticmethod
    def _save_memory(db, project, key, title, body, enabled, pinned, source):
        if key is None:
            key = db.execute("INSERT INTO memories(project,title,body,enabled,pinned,source) VALUES(?,?,?,?,?,?)",
                             (project, title, body, enabled, pinned, source)).lastrowid
        else:
            updated = db.execute("UPDATE memories SET title=?,body=?,enabled=?,pinned=? WHERE project=? AND id=?",
                                 (title, body, enabled, pinned, project, key))
            if not updated.rowcount:
                return None
            db.execute("DELETE FROM memory_fts WHERE rowid=?", (key,))
        db.execute("INSERT INTO memory_fts(rowid,terms) VALUES(?,?)",
                   (key, " ".join(memory_terms(f"{title} {title} {body}"))))
        return key

    def delete_memory(self, project, key):
        with closing(self.connect()) as db, db:
            if db.execute("DELETE FROM memories WHERE project=? AND id=?", (project, key)).rowcount:
                db.execute("DELETE FROM memory_fts WHERE rowid=?", (key,))

    def event(self, task, run, kind, data):
        self._query("INSERT INTO events(task,run,kind,body) VALUES(?,?,?,?)",
                    (task, run, kind, json.dumps(data, ensure_ascii=False)))
        self.event_changed(task)

    def events(self, task, kind=None):
        return [{"run": row["run"], "kind": row["kind"], "time": row["time"], "data": json.loads(row["body"])}
                for row in self._query(
                    "SELECT * FROM events WHERE task=? AND (? IS NULL OR kind=?) ORDER BY id",
                    (task, kind, kind))]

    def event_records(self, task, after):
        return [{"seq": row["id"], "run": row["run"], "kind": row["kind"], "time": row["time"],
                 "data": json.loads(row["body"])} for row in self._query(
                     "SELECT * FROM events WHERE task=? AND id>? ORDER BY id", (task, after))]

    def event_cursor(self, task):
        return self._query("SELECT COALESCE(MAX(id),0) FROM events WHERE task=?", (task,))[0][0]

    def desktop_notice_cursor(self):
        return self._query("SELECT COALESCE(MAX(id),0) FROM events")[0][0]

    def desktop_notice_events(self, after, through):
        return [(row["id"], row["task"], row["kind"], json.loads(row["body"])) for row in self._query("""
            SELECT id,task,kind,body FROM events WHERE id>? AND id<=?
              AND (kind IN ('desktop_notification','transport_approval_requested','schedule_finished','sidecar_work_interrupted')
                   OR (kind='transport_finished' AND json_extract(body,'$.status')='已中断'))
            ORDER BY id
        """, (after, through))]

    def register_submission(self, task, request_id, prompt_hash, *, active):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT prompt_hash FROM session_submissions WHERE task=? AND request_id=?",
                                  (task, request_id)).fetchone()
            if existing is not None:
                return "duplicate" if existing[0] == prompt_hash else "request_conflict"
            if active:
                return "task_busy"
            db.execute("INSERT INTO session_submissions VALUES(?,?,?)", (task, request_id, prompt_hash))
            db.execute("INSERT INTO events(task,kind,body) VALUES(?,?,?)",
                       (task, "transport_submitted", json.dumps({"request_id": request_id})))
        self.event_changed(task)
        return "accepted"

    def interrupt_transport_submissions(self):
        # Older SQLite versions truncate decoded JSON strings at a NUL.
        self._query("""
            INSERT INTO events(task,kind,body)
            SELECT receipt.task, 'transport_finished', json_object('request_id', receipt.request_id, 'status', ?)
            FROM session_submissions AS receipt
            WHERE NOT EXISTS (
                SELECT 1 FROM events
                WHERE task=receipt.task AND kind='transport_finished'
                  AND body -> '$.request_id' = json_quote(receipt.request_id)
            )
            ORDER BY receipt.rowid
        """, ("已中断",))

    def settings(self, category):
        return {row["name"]: json.loads(row["body"]) for row in self._query(
            "SELECT name,body FROM settings WHERE category=? ORDER BY name", (category,))}

    def round_checkpoint(self, run):
        rows = self._query("SELECT body FROM settings WHERE category='round_checkpoints' AND name=?", (str(run),))
        return json.loads(rows[0]["body"]) if rows else None

    def diagnostic_events(self):
        return [dict(row) for row in self._query("""
            SELECT time,kind FROM events
            WHERE kind IN ('sidecar_work_interrupted','recovery_uncertain_tool','hook_error','review_error','model_fallback','search_diagnostic')
            ORDER BY id DESC LIMIT 20
        """)]

    def expire_round_checkpoint(self, run):
        with closing(self.connect()) as db, db:
            db.execute("DELETE FROM settings WHERE category='round_checkpoints' AND name=?", (str(run),))
            db.execute("""INSERT INTO events(task,run,kind,body)
                          SELECT task,id,'round_checkpoint_expired',json_object('run',id) FROM runs WHERE id=?""", (run,))

    def setting_stamp(self, category, name):
        """Invalidate in-process derived data even when a setting is removed and restored."""
        return self._setting_stamps.setdefault((category, name), object())

    def save(self, category, name, data):
        self._query("INSERT OR REPLACE INTO settings VALUES(?,?,?)",
                    (category, name, json.dumps(data, ensure_ascii=False)))
        self._setting_stamps.pop((category, name), None)

    def save_workspace_selection(self, project, task):
        # The project and its selected conversation must either both change or both stay put.
        self._query("""INSERT OR REPLACE INTO settings(category, name, body)
                       VALUES ('ui', 'current_project', ?), ('selected_conversations', ?, ?)""",
                    (json.dumps(project, ensure_ascii=False), project, json.dumps(task)))
        self._setting_stamps.pop(("ui", "current_project"), None)
        self._setting_stamps.pop(("selected_conversations", project), None)

    def delete(self, category, name):
        self._query("DELETE FROM settings WHERE category=? AND name=?", (category, name))
        self._setting_stamps.pop((category, name), None)
