import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone


def stamp():
    return datetime.now(timezone.utc).isoformat()


class Records:
    def __init__(self, store, scope, kind):
        self.store = store
        self.category = "collaboration:" + kind
        self.scope = str(scope)

    def load(self):
        with closing(sqlite3.connect(self.store.path)) as db:
            return self._read(db)

    def _read(self, db):
        row = db.execute("SELECT body FROM settings WHERE category=? AND name=?",
                         (self.category, self.scope)).fetchone()
        return json.loads(row[0]) if row else {}

    @contextmanager
    def change(self, with_db=False):
        with closing(sqlite3.connect(self.store.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            data = self._read(db)
            yield (data, db) if with_db else data
            db.execute("INSERT OR REPLACE INTO settings VALUES(?,?,?)",
                       (self.category, self.scope, json.dumps(data, ensure_ascii=False)))
