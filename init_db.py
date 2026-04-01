import sqlite3
import os
import hashlib

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "erp.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS locations (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    name    TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS parts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    mpn         TEXT NOT NULL,
    part_no     TEXT,
    hoags_pn    TEXT UNIQUE,
    description TEXT,
    footprint   TEXT,
    category    TEXT,
    make        TEXT,
    created_at  DATETIME DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS part_price_history (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    part_id        INTEGER NOT NULL REFERENCES parts(id),
    unit_price_usd REAL NOT NULL,
    supplier       TEXT,
    reference      TEXT,
    created_by     TEXT,
    created_at     DATETIME DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS inventory (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    part_id        INTEGER NOT NULL REFERENCES parts(id),
    location_id    INTEGER NOT NULL REFERENCES locations(id),
    quantity       REAL DEFAULT 0,
    unit_price_usd REAL DEFAULT 0,
    updated_at     DATETIME DEFAULT CURRENT_TIMESTAMP,
    remarks        TEXT,
    box            TEXT
);
CREATE TABLE IF NOT EXISTS transactions (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    part_id          INTEGER NOT NULL REFERENCES parts(id),
    type             TEXT NOT NULL,
    quantity         REAL NOT NULL,
    from_location_id INTEGER REFERENCES locations(id),
    to_location_id   INTEGER REFERENCES locations(id),
    unit_price_usd   REAL,
    reference        TEXT,
    notes            TEXT,
    created_by       TEXT DEFAULT 'system',
    created_at       DATETIME DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL,
    email         TEXT NOT NULL UNIQUE,
    role          TEXT NOT NULL DEFAULT 'viewer',
    password_hash TEXT NOT NULL,
    active        INTEGER DEFAULT 1,
    created_at    DATETIME DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS projects (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    name     TEXT NOT NULL UNIQUE,
    customer TEXT,
    status   TEXT DEFAULT 'active'
);
CREATE TABLE IF NOT EXISTS boms (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id   INTEGER NOT NULL REFERENCES projects(id),
    version      TEXT NOT NULL DEFAULT 'v1.0',
    status       TEXT DEFAULT 'draft',
    reviewed_by  TEXT,
    reviewed_at  DATETIME,
    review_notes TEXT,
    created_by   TEXT,
    created_at   DATETIME DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS bom_items (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    bom_id      INTEGER NOT NULL REFERENCES boms(id),
    part_id     INTEGER REFERENCES parts(id),
    mpn         TEXT,
    reference   TEXT,
    quantity    REAL NOT NULL,
    footprint   TEXT,
    description TEXT
);
CREATE TABLE IF NOT EXISTS contacts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    type       TEXT NOT NULL,
    name       TEXT NOT NULL,
    company    TEXT,
    email      TEXT,
    phone      TEXT,
    website    TEXT,
    notes      TEXT,
    created_by TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS orders (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    customer   TEXT,
    quantity   INTEGER,
    status     TEXT DEFAULT 'order_received',
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
);
"""

def pw(p): return hashlib.sha256(p.encode()).hexdigest()

def init():
    conn = sqlite3.connect(DB_PATH)
    conn.executescript(SCHEMA)

    # Migrate boms table columns safely
    for col, coldef in [
        ("reviewed_by",  "TEXT"),
        ("reviewed_at",  "DATETIME"),
        ("review_notes", "TEXT"),
    ]:
        try:
            conn.execute(f"ALTER TABLE boms ADD COLUMN {col} {coldef}")
        except Exception:
            pass

    # Migrate parts table columns safely
    for col, coldef in [("hoags_pn", "TEXT UNIQUE")]:
        try:
            conn.execute(f"ALTER TABLE parts ADD COLUMN {col} {coldef}")
        except Exception:
            pass

    for loc in ["Hoags Store", "Switchy", "EMS", "R&D", "Transit"]:
        conn.execute("INSERT OR IGNORE INTO locations (name) VALUES (?)", (loc,))

    # Default users: admin / viewer / user / reviewer / manager
    users = [
        ('Admin',      'velu@hoags.in',      'admin',    pw('hoags@123')),
        ('Viewer',     'viewer@hoags.in',    'viewer',   pw('viewer@123')),
        ('Store User', 'store@hoags.in',     'user',     pw('store@123')),
        ('Reviewer',   'reviewer@hoags.in',  'reviewer', pw('review@123')),
        ('Manager',    'manager@hoags.in',   'manager',  pw('mgr@123')),
    ]
    for name, email, role, phash in users:
        conn.execute("""INSERT OR IGNORE INTO users (name, email, role, password_hash)
                        VALUES (?,?,?,?)""", (name, email, role, phash))

    conn.commit()
    conn.close()
    print("DB initialized:", DB_PATH)

if __name__ == "__main__":
    init()
