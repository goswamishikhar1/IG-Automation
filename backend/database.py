"""InstaFlow v2 — Database Layer (SQLite)"""
import sqlite3, json, os
from typing import Optional, List

DB_PATH = os.environ.get("DB_PATH", "instaflow.db")


class Database:
    def __init__(self, path: str = DB_PATH):
        self.path = path
        self._init()

    def _conn(self):
        c = sqlite3.connect(self.path, check_same_thread=False)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        return c

    def _init(self):
        with self._conn() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS accounts (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                ig_user_id    TEXT UNIQUE NOT NULL,
                username      TEXT NOT NULL,
                access_token  TEXT NOT NULL,
                token_expires TEXT DEFAULT '',
                app_id        TEXT DEFAULT '',
                app_secret    TEXT DEFAULT '',
                webhook_token TEXT DEFAULT '',
                dm_enabled    INTEGER DEFAULT 0,
                is_active     INTEGER DEFAULT 1,
                created_at    TEXT DEFAULT (datetime('now','localtime'))
            );
            CREATE TABLE IF NOT EXISTS workflows (
                id                  INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id          INTEGER NOT NULL,
                name                TEXT NOT NULL,
                post_mode           TEXT DEFAULT 'specific',
                post_url            TEXT DEFAULT '',
                media_id            TEXT DEFAULT '',
                trigger_keyword     TEXT NOT NULL,
                action              TEXT DEFAULT 'dm',
                reply_variations    TEXT DEFAULT '[]',
                dm_message          TEXT DEFAULT '',
                follow_gate_enabled INTEGER DEFAULT 0,
                follow_gate_message TEXT DEFAULT '',
                link_url            TEXT DEFAULT '',
                is_active           INTEGER DEFAULT 1,
                created_at          TEXT DEFAULT (datetime('now','localtime')),
                FOREIGN KEY(account_id) REFERENCES accounts(id)
            );
            CREATE TABLE IF NOT EXISTS processed_comments (
                workflow_id INTEGER,
                comment_id  TEXT,
                PRIMARY KEY (workflow_id, comment_id)
            );
            CREATE TABLE IF NOT EXISTS follow_gate_queue (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                workflow_id INTEGER,
                ig_user_id  TEXT,
                username    TEXT,
                comment_id  TEXT,
                media_id    TEXT DEFAULT '',
                created_at  TEXT DEFAULT (datetime('now','localtime'))
            );
            CREATE TABLE IF NOT EXISTS logs (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id    INTEGER,
                workflow_id   INTEGER,
                workflow_name TEXT,
                action        TEXT,
                target_user   TEXT,
                comment       TEXT,
                status        TEXT,
                created_at    TEXT DEFAULT (datetime('now','localtime'))
            );
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY, value TEXT
            );
            """)

    # ── ACCOUNTS ──────────────────────────────────────────────────────────

    def upsert_account(self, d: dict) -> int:
        with self._conn() as c:
            row = c.execute("SELECT id FROM accounts WHERE ig_user_id=?",
                            (d["ig_user_id"],)).fetchone()
            if row:
                c.execute("""UPDATE accounts SET username=?,access_token=?,app_id=?,
                    app_secret=?,webhook_token=?,dm_enabled=? WHERE ig_user_id=?""",
                    (d["username"], d["access_token"], d.get("app_id",""),
                     d.get("app_secret",""), d.get("webhook_token",""),
                     int(d.get("dm_enabled", 0)), d["ig_user_id"]))
                return row["id"]
            cur = c.execute("""INSERT INTO accounts
                (ig_user_id,username,access_token,app_id,app_secret,webhook_token,dm_enabled)
                VALUES (?,?,?,?,?,?,?)""",
                (d["ig_user_id"], d["username"], d["access_token"],
                 d.get("app_id",""), d.get("app_secret",""),
                 d.get("webhook_token",""), int(d.get("dm_enabled",0))))
            return cur.lastrowid

    def get_accounts(self) -> List[dict]:
        with self._conn() as c:
            return [dict(r) for r in c.execute(
                "SELECT * FROM accounts WHERE is_active=1 ORDER BY created_at DESC"
            ).fetchall()]

    def get_account(self, aid: int) -> Optional[dict]:
        with self._conn() as c:
            r = c.execute("SELECT * FROM accounts WHERE id=?", (aid,)).fetchone()
            return dict(r) if r else None

    def get_account_by_ig_id(self, ig_id: str) -> Optional[dict]:
        with self._conn() as c:
            r = c.execute("SELECT * FROM accounts WHERE ig_user_id=?", (ig_id,)).fetchone()
            return dict(r) if r else None

    def delete_account(self, aid: int):
        with self._conn() as c:
            c.execute("DELETE FROM accounts WHERE id=?", (aid,))

    # ── WORKFLOWS ─────────────────────────────────────────────────────────

    def create_workflow(self, d: dict) -> int:
        with self._conn() as c:
            cur = c.execute("""INSERT INTO workflows
                (account_id,name,post_mode,post_url,media_id,trigger_keyword,
                 action,reply_variations,dm_message,follow_gate_enabled,
                 follow_gate_message,link_url,is_active)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (d["account_id"], d["name"], d.get("post_mode","specific"),
                 d.get("post_url",""), d.get("media_id",""), d["trigger_keyword"],
                 d.get("action","dm"), json.dumps(d.get("reply_variations",[])),
                 d.get("dm_message",""), int(d.get("follow_gate_enabled",False)),
                 d.get("follow_gate_message",""), d.get("link_url",""),
                 int(d.get("is_active",True))))
            return cur.lastrowid

    def _parse_wf(self, r) -> dict:
        d = dict(r)
        try: d["reply_variations"] = json.loads(d.get("reply_variations") or "[]")
        except: d["reply_variations"] = []
        return d

    def get_workflows(self, account_id: Optional[int] = None) -> List[dict]:
        with self._conn() as c:
            q = "SELECT * FROM workflows WHERE account_id=? ORDER BY created_at DESC" if account_id \
                else "SELECT * FROM workflows ORDER BY created_at DESC"
            p = (account_id,) if account_id else ()
            return [self._parse_wf(r) for r in c.execute(q, p).fetchall()]

    def get_active_workflows(self) -> List[dict]:
        with self._conn() as c:
            rows = c.execute("""SELECT w.*,a.access_token,a.ig_user_id as acc_ig_id,
                a.username as acc_username,a.app_secret as acc_secret
                FROM workflows w JOIN accounts a ON w.account_id=a.id
                WHERE w.is_active=1 AND a.is_active=1""").fetchall()
            return [self._parse_wf(r) for r in rows]

    def update_workflow(self, wid: int, d: dict):
        with self._conn() as c:
            c.execute("""UPDATE workflows SET name=?,post_mode=?,post_url=?,media_id=?,
                trigger_keyword=?,action=?,reply_variations=?,dm_message=?,
                follow_gate_enabled=?,follow_gate_message=?,link_url=? WHERE id=?""",
                (d["name"], d.get("post_mode","specific"), d.get("post_url",""),
                 d.get("media_id",""), d["trigger_keyword"], d.get("action","dm"),
                 json.dumps(d.get("reply_variations",[])), d.get("dm_message",""),
                 int(d.get("follow_gate_enabled",False)), d.get("follow_gate_message",""),
                 d.get("link_url",""), wid))

    def set_workflow_active(self, wid: int, active: bool):
        with self._conn() as c:
            c.execute("UPDATE workflows SET is_active=? WHERE id=?", (int(active), wid))

    def set_workflow_media_id(self, wid: int, media_id: str):
        with self._conn() as c:
            c.execute("UPDATE workflows SET media_id=? WHERE id=?", (media_id, wid))

    def duplicate_workflow(self, wid: int) -> Optional[int]:
        with self._conn() as c:
            r = c.execute("SELECT * FROM workflows WHERE id=?", (wid,)).fetchone()
            if not r: return None
            d = dict(r)
            cur = c.execute("""INSERT INTO workflows
                (account_id,name,post_mode,post_url,media_id,trigger_keyword,action,
                 reply_variations,dm_message,follow_gate_enabled,follow_gate_message,link_url,is_active)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0)""",
                (d["account_id"], d["name"]+" (copy)", d.get("post_mode","specific"),
                 d.get("post_url",""), d.get("media_id",""), d["trigger_keyword"],
                 d.get("action","dm"), d.get("reply_variations","[]"), d.get("dm_message",""),
                 d.get("follow_gate_enabled",0), d.get("follow_gate_message",""), d.get("link_url","")))
            return cur.lastrowid

    def delete_workflow(self, wid: int):
        with self._conn() as c:
            c.execute("DELETE FROM workflows WHERE id=?", (wid,))
            c.execute("DELETE FROM processed_comments WHERE workflow_id=?", (wid,))
            c.execute("DELETE FROM follow_gate_queue WHERE workflow_id=?", (wid,))

    # ── TRACKING ──────────────────────────────────────────────────────────

    def is_comment_processed(self, wid: int, cid: str) -> bool:
        with self._conn() as c:
            return c.execute("SELECT 1 FROM processed_comments WHERE workflow_id=? AND comment_id=?",
                             (wid, cid)).fetchone() is not None

    def mark_processed(self, wid: int, cid: str):
        with self._conn() as c:
            c.execute("INSERT OR IGNORE INTO processed_comments VALUES (?,?)", (wid, cid))

    # ── FOLLOW GATE ───────────────────────────────────────────────────────

    def add_follow_gate(self, d: dict):
        with self._conn() as c:
            c.execute("INSERT OR IGNORE INTO follow_gate_queue (workflow_id,ig_user_id,username,comment_id,media_id) VALUES (?,?,?,?,?)",
                      (d["workflow_id"], d["ig_user_id"], d["username"], d.get("comment_id",""), d.get("media_id","")))

    def get_follow_gate_queue(self) -> List[dict]:
        with self._conn() as c:
            return [dict(r) for r in c.execute("SELECT * FROM follow_gate_queue ORDER BY created_at ASC").fetchall()]

    def remove_follow_gate(self, qid: int):
        with self._conn() as c:
            c.execute("DELETE FROM follow_gate_queue WHERE id=?", (qid,))

    def is_in_follow_gate(self, wid: int, ig_user_id: str) -> bool:
        with self._conn() as c:
            return c.execute("SELECT 1 FROM follow_gate_queue WHERE workflow_id=? AND ig_user_id=?",
                             (wid, ig_user_id)).fetchone() is not None

    # ── LOGS ──────────────────────────────────────────────────────────────

    def add_log(self, d: dict):
        with self._conn() as c:
            c.execute("INSERT INTO logs (account_id,workflow_id,workflow_name,action,target_user,comment,status) VALUES (?,?,?,?,?,?,?)",
                      (d.get("account_id"), d.get("workflow_id"), d.get("workflow_name"),
                       d.get("action"), d.get("target_user"), d.get("comment"), d.get("status")))

    def get_logs(self, account_id: Optional[int] = None, limit: int = 200) -> List[dict]:
        with self._conn() as c:
            if account_id:
                rows = c.execute("SELECT * FROM logs WHERE account_id=? ORDER BY created_at DESC LIMIT ?",
                                 (account_id, limit)).fetchall()
            else:
                rows = c.execute("SELECT * FROM logs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
            return [dict(r) for r in rows]

    def clear_logs(self, account_id: Optional[int] = None):
        with self._conn() as c:
            if account_id:
                c.execute("DELETE FROM logs WHERE account_id=?", (account_id,))
            else:
                c.execute("DELETE FROM logs")

    # ── STATS ─────────────────────────────────────────────────────────────

    def get_stats(self, account_id: Optional[int] = None) -> dict:
        with self._conn() as c:
            p = (account_id,) if account_id else ()
            base = "WHERE account_id=?" if account_id else ""
            dms     = c.execute(f"SELECT COUNT(*) FROM logs {base}{' AND' if base else 'WHERE'} action='DM' AND status='success'", p).fetchone()[0]
            replies = c.execute(f"SELECT COUNT(*) FROM logs {base}{' AND' if base else 'WHERE'} action='Reply' AND status='success'", p).fetchone()[0]
            errors  = c.execute(f"SELECT COUNT(*) FROM logs {base}{' AND' if base else 'WHERE'} status LIKE 'error%'", p).fetchone()[0]
            wf_p    = (account_id,) if account_id else ()
            wf_q    = "WHERE account_id=? AND is_active=1" if account_id else "WHERE is_active=1"
            active  = c.execute(f"SELECT COUNT(*) FROM workflows {wf_q}", wf_p).fetchone()[0]
            gate    = c.execute("SELECT COUNT(*) FROM follow_gate_queue").fetchone()[0]
        return {"dms": dms, "replies": replies, "errors": errors,
                "active_workflows": active, "follow_gate_queue": gate}

    # ── SETTINGS ──────────────────────────────────────────────────────────

    def get(self, key: str, default: str = "") -> str:
        with self._conn() as c:
            r = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            return r["value"] if r else default

    def set(self, key: str, value: str):
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, value))
