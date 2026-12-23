"""Optional crash evidence. Never imported as authority to mutate anything."""
from contextlib import closing
import sqlite3


class RecoveryJournal:
    """Construct in trusted code with a private, local, per-user database path."""
    def __init__(self, path):
        self._path = str(path)
        with closing(self._connect()) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS tasks (
                session TEXT, setting TEXT, phase TEXT, previous TEXT, target TEXT,
                PRIMARY KEY(session, setting))""")
            db.commit()

    def _connect(self):
        db = sqlite3.connect(self._path, timeout=0.5)
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA synchronous=FULL")
        return db

    def record(self, session, setting, phase, previous, target):
        # Never store prompt text, credentials, user data, URIs or approval material.
        with closing(self._connect()) as db:
            if phase == "closed":
                db.execute("DELETE FROM tasks WHERE session=? AND setting=?", (session, setting))
            else:
                db.execute("INSERT OR REPLACE INTO tasks VALUES(?,?,?,?,?)",
                           (session, setting, phase, previous, target))
            db.commit()

    def review(self):
        with closing(self._connect()) as db:
            return db.execute("SELECT * FROM tasks ORDER BY session, setting LIMIT 100").fetchall()
