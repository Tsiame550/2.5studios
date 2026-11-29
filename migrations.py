"""Ordered, versioned schema migrations.

The original tables are still created and patched in app.py (CREATE IF NOT EXISTS + PRAGMA table_info).
Everything added from the admin console onward goes here instead: each step runs once, in order, inside
its own transaction, and is recorded in `schema_version`. To add a change, append a function to
MIGRATIONS - never edit or reorder one that has already shipped.
"""


def _columns(db, table):
    return {row[1] for row in db.execute(f"PRAGMA table_info({table})")}


def m001_staff_role(db):
    """Staff access lives in its own column, separate from the listener/creator `role`."""
    if "staff_role" not in _columns(db, "users"):
        db.execute("ALTER TABLE users ADD COLUMN staff_role TEXT")
    db.execute("CREATE INDEX IF NOT EXISTS idx_users_staff ON users(staff_role) WHERE staff_role IS NOT NULL")


def m002_admin_audit(db):
    """Append-only record of everything staff do. Triggers block UPDATE and DELETE at the database level."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS admin_audit (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          actor_id INTEGER,                 -- no foreign key: history must outlive the account
          actor_name TEXT NOT NULL,
          action TEXT NOT NULL,             -- dotted, e.g. settings.update, admin.unlock
          target_type TEXT NOT NULL DEFAULT '',
          target_id TEXT NOT NULL DEFAULT '',
          before_json TEXT,
          after_json TEXT,
          ip TEXT NOT NULL DEFAULT '',
          user_agent TEXT NOT NULL DEFAULT ''
        )""")
    db.execute("CREATE INDEX IF NOT EXISTS idx_audit_at ON admin_audit(at DESC, id DESC)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_audit_actor ON admin_audit(actor_id, at)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_audit_action ON admin_audit(action, at)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_audit_target ON admin_audit(target_type, target_id)")
    for event in ("UPDATE", "DELETE"):
        db.execute(f"""
            CREATE TRIGGER IF NOT EXISTS admin_audit_no_{event.lower()} BEFORE {event} ON admin_audit
            BEGIN SELECT RAISE(ABORT, 'admin_audit is append-only'); END""")


def m003_site_settings(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS site_settings (
          key TEXT PRIMARY KEY,
          value_json TEXT NOT NULL,
          updated_by INTEGER,
          updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")


def m004_admin_attempts(db):
    """Failed admin password prompts, so unlocking can be rate limited across workers."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS admin_attempts (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          user_id INTEGER,
          ip TEXT NOT NULL DEFAULT '',
          at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
    db.execute("CREATE INDEX IF NOT EXISTS idx_attempts_user ON admin_attempts(user_id, at)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_attempts_ip ON admin_attempts(ip, at)")


def m005_ads(db):
    """Adverts for the landing and Discover pages. Images and videos share one table; where an ad appears is its
    `placement` (the list of valid placements lives in admin/ads_core.py, not in the schema)."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS ads (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          placement TEXT NOT NULL,
          name TEXT NOT NULL,                 -- internal label, never shown to visitors
          kind TEXT NOT NULL CHECK (kind IN ('image', 'video')),
          media TEXT NOT NULL,                -- stored file name under uploads/public/ads
          poster TEXT NOT NULL DEFAULT '',    -- optional still frame for videos
          headline TEXT NOT NULL DEFAULT '',
          body TEXT NOT NULL DEFAULT '',
          cta_label TEXT NOT NULL DEFAULT '',
          link_url TEXT NOT NULL DEFAULT '',
          alt_text TEXT NOT NULL DEFAULT '',
          status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'live', 'paused')),
          starts_at TEXT,                     -- optional UTC dates (YYYY-MM-DD), inclusive
          ends_at TEXT,
          views INTEGER NOT NULL DEFAULT 0,
          clicks INTEGER NOT NULL DEFAULT 0,
          created_by INTEGER,
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
    db.execute("CREATE INDEX IF NOT EXISTS idx_ads_placement ON ads(placement, status)")


def m006_ad_link_targets(db):
    """Ads can point at a creator's profile or one listing (by id) instead of a typed address."""
    have = _columns(db, "ads")
    for col, ddl in (("link_type", "TEXT NOT NULL DEFAULT 'none'"), ("link_creator_id", "INTEGER"),
                     ("link_product_id", "INTEGER")):
        if col not in have:
            db.execute(f"ALTER TABLE ads ADD COLUMN {col} {ddl}")
    db.execute("UPDATE ads SET link_type = 'custom' WHERE link_url != '' AND link_type = 'none'")


MIGRATIONS = [
    (1, "users.staff_role", m001_staff_role),
    (2, "admin_audit", m002_admin_audit),
    (3, "site_settings", m003_site_settings),
    (4, "admin_attempts", m004_admin_attempts),
    (5, "ads", m005_ads),
    (6, "ad_link_targets", m006_ad_link_targets),
]


def run(db):
    """Apply every migration that has not run yet. `db` is a plain sqlite3 connection."""
    previous = db.isolation_level
    db.isolation_level = None            # we control BEGIN/COMMIT ourselves so DDL is transactional
    try:
        db.execute("""CREATE TABLE IF NOT EXISTS schema_version (
                        version INTEGER PRIMARY KEY, name TEXT NOT NULL,
                        applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
        done = {row[0] for row in db.execute("SELECT version FROM schema_version")}
        for version, name, step in MIGRATIONS:
            if version in done:
                continue
            db.execute("BEGIN IMMEDIATE")
            try:
                # Another worker may have applied it while we waited for the write lock.
                if db.execute("SELECT 1 FROM schema_version WHERE version = ?", (version,)).fetchone():
                    db.execute("ROLLBACK")
                    continue
                step(db)
                db.execute("INSERT INTO schema_version (version, name) VALUES (?, ?)", (version, name))
                db.execute("COMMIT")
            except Exception:
                db.execute("ROLLBACK")
                raise
    finally:
        db.isolation_level = previous