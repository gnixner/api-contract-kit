"""SQLite state: accounts, tokens, namespaces, operations, audit, site_state.

SQLite is bookkeeping and recovery intent; the public contract is the current
snapshot on disk. Nothing here is a second public switch.
"""
import json
import os
import sqlite3

from .util import utcnow

SCHEMA_VERSION = 4

# Retain the operation and its audit history. Only completed keys can expire.
_EXPIRED_KEY = "status != 'pending' AND julianday(finished_at) <= julianday('now', '-30 days')"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_migrations (
  version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS accounts (
  id TEXT PRIMARY KEY,
  label TEXT NOT NULL,
  is_admin INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','frozen')),
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tokens (
  id TEXT PRIMARY KEY,
  account_id TEXT NOT NULL REFERENCES accounts(id),
  namespace TEXT,
  token_hash TEXT NOT NULL UNIQUE,
  label TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  last_used_at TEXT,
  revoked_at TEXT,
  revoked_reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_tokens_account ON tokens(account_id);
CREATE TABLE IF NOT EXISTS namespaces (
  id TEXT PRIMARY KEY,
  owner_account_id TEXT NOT NULL REFERENCES accounts(id),
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','deprecated','deleted')),
  display_name TEXT NOT NULL DEFAULT '',
  description TEXT NOT NULL DEFAULT '',
  tags TEXT NOT NULL DEFAULT '[]',
  maintainers TEXT NOT NULL DEFAULT '[]',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS versions (
  namespace TEXT NOT NULL REFERENCES namespaces(id),
  version TEXT NOT NULL,
  filename TEXT NOT NULL,
  compatible_core TEXT NOT NULL,
  changes TEXT NOT NULL DEFAULT '[]',
  size INTEGER NOT NULL,
  sha256 TEXT NOT NULL,
  published_at TEXT NOT NULL,
  PRIMARY KEY (namespace, version)
);
CREATE TABLE IF NOT EXISTS core_versions (
  version TEXT PRIMARY KEY,
  filename TEXT NOT NULL,
  size INTEGER NOT NULL,
  sha256 TEXT NOT NULL,
  published_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS operations (
  id TEXT PRIMARY KEY,
  account_id TEXT NOT NULL,
  action TEXT NOT NULL,
  target TEXT NOT NULL DEFAULT '',
  idempotency_key TEXT,
  request_hash TEXT,
  payload TEXT,
  status TEXT NOT NULL CHECK (status IN ('pending','done','aborted','failed')),
  target_generation TEXT,
  response TEXT,
  error TEXT,
  created_at TEXT NOT NULL,
  finished_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_operations_idem
  ON operations(account_id, idempotency_key) WHERE idempotency_key IS NOT NULL;
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT NOT NULL,
  actor_account TEXT,
  actor_token TEXT,
  namespace TEXT,
  action TEXT NOT NULL,
  detail TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS site_state (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reserved_ids (
  id TEXT PRIMARY KEY,
  reason TEXT NOT NULL,
  created_at TEXT NOT NULL
);
"""


def connect(db_path):
    # The write lock serializes writers; a deployed service is single process.
    # Reads are simple selects, so one shared connection is safe for the MVP.
    conn = sqlite3.connect(str(db_path), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def migrate(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations ("
                 " version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
    row = conn.execute("SELECT MAX(version) v FROM schema_migrations").fetchone()
    current = row["v"] or 0
    if current > SCHEMA_VERSION:
        raise RuntimeError("unsupported schema version %s" % current)
    if current == SCHEMA_VERSION:
        return
    # executescript can commit a pending transaction before running its script.
    # Start inside the script so schema changes and version records commit together.
    with conn:
        if current == 0:
            conn.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA)
        elif current == 1:
            # v1 -> v2: generations become TEXT (zero-padded), operations carry the
            # materialization payload and the pre-generated response for recovery.
            conn.executescript("""
    BEGIN IMMEDIATE;
    CREATE TABLE operations_next (
      id TEXT PRIMARY KEY,
      account_id TEXT NOT NULL,
      action TEXT NOT NULL,
      target TEXT NOT NULL DEFAULT '',
      idempotency_key TEXT,
      request_hash TEXT,
      payload TEXT,
      status TEXT NOT NULL CHECK (status IN ('pending','done','aborted','failed')),
      target_generation TEXT,
      response TEXT,
      error TEXT,
      created_at TEXT NOT NULL,
      finished_at TEXT
    );
    INSERT INTO operations_next
      SELECT id, account_id, action, target, idempotency_key, request_hash, NULL, status,
             CASE WHEN target_generation IS NULL THEN NULL
                  ELSE printf('%06d', target_generation) END,
             response, error, created_at, finished_at
      FROM operations;
    DROP TABLE operations;
    ALTER TABLE operations_next RENAME TO operations;
    CREATE UNIQUE INDEX IF NOT EXISTS idx_operations_idem
      ON operations(account_id, idempotency_key) WHERE idempotency_key IS NOT NULL;
    """)
        else:
            conn.execute("BEGIN IMMEDIATE")
        if current in (1, 2):
            conn.execute("ALTER TABLE namespaces ADD COLUMN maintainers TEXT NOT NULL DEFAULT '[]'")
        access_schema = """CREATE TABLE profile_access (
            namespace TEXT NOT NULL REFERENCES namespaces(id),
            account_id TEXT NOT NULL REFERENCES accounts(id),
            granted_by TEXT NOT NULL REFERENCES accounts(id),
            granted_at TEXT NOT NULL,
            revoked_at TEXT,
            PRIMARY KEY(namespace, account_id))"""
        # A previous v3 upgrade could stop after creating this empty table.
        # Resume only the exact known schema instead of ignoring an incompatible table.
        existing = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='profile_access'").fetchone()
        if existing is None:
            conn.execute(access_schema)
        elif (current != 3 or existing["sql"].split() != access_schema.split() or
              conn.execute("SELECT 1 FROM profile_access LIMIT 1").fetchone()):
            raise RuntimeError("unexpected profile_access table before migration")
        for version in range(current + 1, SCHEMA_VERSION + 1):
            conn.execute("INSERT INTO schema_migrations(version, applied_at) VALUES(?, ?)",
                         (version, utcnow()))


class Store:
    """Thin typed access layer. All methods run inside the caller's transaction."""

    def __init__(self, conn):
        self.conn = conn

    # -- accounts & tokens -------------------------------------------------
    def create_account(self, account_id, label, is_admin=False):
        self.conn.execute(
            "INSERT INTO accounts(id, label, is_admin, created_at) VALUES(?,?,?,?)",
            (account_id, label, 1 if is_admin else 0, utcnow()))

    def get_account(self, account_id):
        return self.conn.execute("SELECT * FROM accounts WHERE id=?",
                                 (account_id,)).fetchone()

    def set_account_status(self, account_id, status):
        self.conn.execute("UPDATE accounts SET status=? WHERE id=?",
                          (status, account_id))

    def add_token(self, token_id, account_id, namespace, token_hash, label):
        self.conn.execute(
            "INSERT INTO tokens(id, account_id, namespace, token_hash, label, created_at)"
            " VALUES(?,?,?,?,?,?)",
            (token_id, account_id, namespace, token_hash, label, utcnow()))

    def find_token(self, token_hash):
        return self.conn.execute("SELECT * FROM tokens WHERE token_hash=?",
                                 (token_hash,)).fetchone()

    def get_token(self, token_id):
        return self.conn.execute("SELECT * FROM tokens WHERE id=?",
                                 (token_id,)).fetchone()

    def list_tokens(self, account_id=None):
        if account_id:
            return self.conn.execute(
                "SELECT * FROM tokens WHERE account_id=? ORDER BY created_at", (account_id,)).fetchall()
        return self.conn.execute("SELECT * FROM tokens ORDER BY created_at").fetchall()

    def revoke_token(self, token_id, reason):
        self.conn.execute(
            "UPDATE tokens SET revoked_at=?, revoked_reason=? WHERE id=? AND revoked_at IS NULL",
            (utcnow(), reason, token_id))

    def revoke_tokens_for(self, account_id=None, namespace=None, reason=""):
        if account_id is not None and namespace is not None:
            return self.conn.execute(
                "UPDATE tokens SET revoked_at=?, revoked_reason=? "
                "WHERE namespace=? AND account_id=? AND revoked_at IS NULL",
                (utcnow(), reason, namespace, account_id)).rowcount
        if namespace is not None:
            self.conn.execute(
                "UPDATE tokens SET revoked_at=?, revoked_reason=? WHERE namespace=? AND revoked_at IS NULL",
                (utcnow(), reason, namespace))
        elif account_id is not None:
            self.conn.execute(
                "UPDATE tokens SET revoked_at=?, revoked_reason=? WHERE account_id=? AND revoked_at IS NULL",
                (utcnow(), reason, account_id))

    def touch_token(self, token_id):
        self.conn.execute("UPDATE tokens SET last_used_at=? WHERE id=?",
                          (utcnow(), token_id))

    def profile_access(self, namespace, account_id):
        return self.conn.execute(
            "SELECT * FROM profile_access WHERE namespace=? AND account_id=?",
            (namespace, account_id)).fetchone()

    def list_access(self, namespace):
        return [r[0] for r in self.conn.execute(
            "SELECT account_id FROM profile_access WHERE namespace=? AND revoked_at IS NULL ORDER BY account_id",
            (namespace,))]

    def legacy_accounts(self, namespace):
        return [r[0] for r in self.conn.execute(
            "SELECT DISTINCT account_id FROM tokens WHERE namespace=? AND revoked_at IS NULL ORDER BY account_id",
            (namespace,))]

    def set_profile_access(self, namespace, account_id, granted_by, active):
        now = utcnow()
        self.conn.execute(
            "INSERT INTO profile_access(namespace,account_id,granted_by,granted_at,revoked_at) "
            "VALUES(?,?,?,?,?) ON CONFLICT(namespace,account_id) DO UPDATE SET "
            "granted_by=excluded.granted_by,granted_at=excluded.granted_at,revoked_at=excluded.revoked_at",
            (namespace, account_id, granted_by, now, None if active else now))

    # -- namespaces ---------------------------------------------------------
    def create_namespace(self, ns_id, owner, display_name):
        now = utcnow()
        self.conn.execute(
            "INSERT INTO namespaces(id, owner_account_id, display_name, created_at, updated_at)"
            " VALUES(?,?,?,?,?)", (ns_id, owner, display_name, now, now))

    def get_namespace(self, ns_id):
        return self.conn.execute("SELECT * FROM namespaces WHERE id=?",
                                 (ns_id,)).fetchone()

    def list_namespaces(self, include_deleted=True):
        if include_deleted:
            return self.conn.execute("SELECT * FROM namespaces ORDER BY id").fetchall()
        return self.conn.execute(
            "SELECT * FROM namespaces WHERE status != 'deleted' ORDER BY id").fetchall()

    def set_namespace_status(self, ns_id, status):
        self.conn.execute("UPDATE namespaces SET status=?, updated_at=? WHERE id=?",
                          (status, utcnow(), ns_id))

    def set_namespace_metadata(self, ns_id, display_name, description, tags, maintainers):
        self.conn.execute(
            "UPDATE namespaces SET display_name=?, description=?, tags=?, maintainers=?, updated_at=?"
            " WHERE id=?",
            (display_name, description, json.dumps(tags, ensure_ascii=False),
             json.dumps(maintainers, ensure_ascii=False), utcnow(), ns_id))

    def add_version(self, namespace, version, filename, compatible_core, changes, size, sha256):
        self.conn.execute(
            "INSERT INTO versions(namespace, version, filename, compatible_core, changes, size, sha256, published_at)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (namespace, version, filename, compatible_core,
             json.dumps(changes, ensure_ascii=False), size, sha256, utcnow()))

    def get_version(self, namespace, version):
        return self.conn.execute(
            "SELECT * FROM versions WHERE namespace=? AND version=?",
            (namespace, version)).fetchone()

    def list_versions(self, namespace):
        return self.conn.execute(
            "SELECT * FROM versions WHERE namespace=? ORDER BY version", (namespace,)).fetchall()

    def reserved_id_exists(self, ns_id):
        return self.conn.execute("SELECT 1 FROM reserved_ids WHERE id=?",
                                 (ns_id,)).fetchone() is not None

    def add_reserved_id(self, ns_id, reason):
        self.conn.execute(
            "INSERT OR IGNORE INTO reserved_ids(id, reason, created_at) VALUES(?,?,?)",
            (ns_id, reason, utcnow()))

    # -- core ---------------------------------------------------------------
    def add_core_version(self, version, filename, size, sha256):
        self.conn.execute(
            "INSERT INTO core_versions(version, filename, size, sha256, published_at)"
            " VALUES(?,?,?,?,?)", (version, filename, size, sha256, utcnow()))

    def get_core_version(self, version):
        return self.conn.execute("SELECT * FROM core_versions WHERE version=?",
                                 (version,)).fetchone()

    def list_core_versions(self):
        return self.conn.execute("SELECT * FROM core_versions ORDER BY version").fetchall()

    # -- operations & audit ---------------------------------------------------
    def insert_operation(self, op_id, account_id, action, target, idem_key, request_hash,
                         payload, target_generation, response):
        if idem_key is not None:
            # Release the unique slot in the same transaction as its replacement.
            self.conn.execute(
                "UPDATE operations SET idempotency_key=NULL WHERE account_id=? "
                "AND idempotency_key=? AND " + _EXPIRED_KEY, (account_id, idem_key))
        self.conn.execute(
            "INSERT INTO operations(id, account_id, action, target, idempotency_key,"
            " request_hash, payload, status, target_generation, response, created_at)"
            " VALUES(?,?,?,?,?,?,?,'pending',?,?,?)",
            (op_id, account_id, action, target, idem_key, request_hash,
             json.dumps(payload, ensure_ascii=False), target_generation,
             json.dumps(response, ensure_ascii=False), utcnow()))

    def get_operation(self, op_id):
        return self.conn.execute("SELECT * FROM operations WHERE id=?",
                                 (op_id,)).fetchone()

    def find_idempotent(self, account_id, idem_key):
        return self.conn.execute(
            "SELECT * FROM operations WHERE account_id=? AND idempotency_key=? "
            "AND NOT COALESCE((" + _EXPIRED_KEY + "), 0)",
            (account_id, idem_key)).fetchone()

    def list_pending_operations(self):
        return self.conn.execute(
            "SELECT * FROM operations WHERE status='pending' ORDER BY created_at").fetchall()

    def finish_operation(self, op_id, status, response=None, error=None):
        self.conn.execute(
            "UPDATE operations SET status=?, response=?, error=?, finished_at=? WHERE id=?",
            (status, json.dumps(response, ensure_ascii=False) if response is not None else None,
             error, utcnow(), op_id))

    def audit(self, actor_account, actor_token, namespace, action, detail):
        self.conn.execute(
            "INSERT INTO audit(at, actor_account, actor_token, namespace, action, detail)"
            " VALUES(?,?,?,?,?,?)",
            (utcnow(), actor_account, actor_token, namespace, action,
             json.dumps(detail, ensure_ascii=False)))

    # -- site_state ------------------------------------------------------------
    def get_site_state(self, key, default=None):
        row = self.conn.execute("SELECT value FROM site_state WHERE key=?",
                                (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def set_site_state(self, key, value):
        self.conn.execute(
            "INSERT INTO site_state(key, value) VALUES(?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value, ensure_ascii=False)))
