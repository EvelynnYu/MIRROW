"""Body-free persistent completion identities and book reset watermarks."""
from pathlib import Path
import sqlite3
from contextlib import contextmanager


class BookTurnState:
    def __init__(self, path=None):
        self.path = Path(path or Path(__file__).resolve().parents[1] / 'events' / 'book_turn_state.db')

    @contextmanager
    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=10)
        try:
            with conn:
                conn.execute('CREATE TABLE IF NOT EXISTS completed (seq INTEGER PRIMARY KEY AUTOINCREMENT, session TEXT NOT NULL, turn TEXT NOT NULL, UNIQUE(session,turn))')
                conn.execute('CREATE TABLE IF NOT EXISTS draws (session TEXT NOT NULL, receipt TEXT NOT NULL, start_seq INTEGER NOT NULL, PRIMARY KEY(session,receipt))')
                conn.execute('CREATE TABLE IF NOT EXISTS cleared (session TEXT NOT NULL, receipt TEXT NOT NULL, PRIMARY KEY(session,receipt))')
                yield conn
        finally:
            conn.close()

    def complete(self, session, turn, receipt=''):
        if not session or not turn:
            return
        with self._connect() as conn:
            conn.execute('INSERT OR IGNORE INTO completed(session,turn) VALUES (?,?)', (session, turn))
            seq = conn.execute('SELECT seq FROM completed WHERE session=? AND turn=?', (session, turn)).fetchone()[0]
            if receipt:
                conn.execute('INSERT OR IGNORE INTO draws VALUES (?,?,?)', (session, receipt, seq))

    def active(self, session, receipt, current_turn=''):
        with self._connect() as conn:
            if conn.execute('SELECT 1 FROM cleared WHERE session=? AND receipt=?', (session, receipt)).fetchone():
                return False
            start = conn.execute('SELECT start_seq FROM draws WHERE session=? AND receipt=?', (session, receipt)).fetchone()
            if not start:
                # Old receipts have no invented completed-turn history.
                return True
            count = conn.execute('SELECT COUNT(*) FROM completed WHERE session=? AND seq>=?', (session, start[0])).fetchone()[0]
            replay = conn.execute('SELECT seq FROM completed WHERE session=? AND turn=?', (session, current_turn)).fetchone()
            if replay:
                ordinal = conn.execute('SELECT COUNT(*) FROM completed WHERE session=? AND seq BETWEEN ? AND ?', (session, start[0], replay[0])).fetchone()[0]
                return 1 <= ordinal <= 5
            return count < 5

    def clear(self, session, receipts):
        with self._connect() as conn:
            conn.executemany('INSERT OR IGNORE INTO cleared VALUES (?,?)', ((session, receipt) for receipt in receipts))
