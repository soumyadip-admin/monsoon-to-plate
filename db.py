"""SQLite schema and connection helpers for Monsoon to Plate."""
import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).parent / "data" / "monsoon.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS prices (
    date        TEXT NOT NULL,          -- YYYY-MM-DD, WFP reports on the 15th
    admin1      TEXT,                   -- state
    admin2      TEXT,                   -- district
    market      TEXT NOT NULL,
    market_id   TEXT,
    latitude    REAL,
    longitude   REAL,
    category    TEXT,
    commodity   TEXT NOT NULL,
    unit        TEXT,
    pricetype   TEXT,                   -- Retail / Wholesale
    currency    TEXT,
    price       REAL,
    usdprice    REAL,
    PRIMARY KEY (date, market, commodity, unit, pricetype)
);
CREATE INDEX IF NOT EXISTS idx_prices_commodity ON prices(commodity);
CREATE INDEX IF NOT EXISTS idx_prices_state     ON prices(admin1);
CREATE INDEX IF NOT EXISTS idx_prices_coord     ON prices(latitude, longitude);
-- Covering indexes for the two routes that group over all 216k rows. They
-- cost 14 MB and take /api/commodities from 139 ms to 18 ms, /api/states
-- from 50 ms to 21 ms; a free Render instance is slower than this machine.
CREATE INDEX IF NOT EXISTS idx_prices_commodity_date ON prices(commodity, date);
CREATE INDEX IF NOT EXISTS idx_prices_state_market   ON prices(admin1, market);

CREATE TABLE IF NOT EXISTS weather (
    latitude    REAL NOT NULL,
    longitude   REAL NOT NULL,
    month       TEXT NOT NULL,          -- YYYY-MM
    rain_mm     REAL,
    tmax_c      REAL,
    tmin_c      REAL,
    PRIMARY KEY (latitude, longitude, month)
);

CREATE TABLE IF NOT EXISTS lags (
    market      TEXT NOT NULL,
    commodity   TEXT NOT NULL,
    admin1      TEXT,
    latitude    REAL,
    longitude   REAL,
    best_lag    INTEGER,                -- months between rain and price move
    best_r      REAL,                   -- correlation at that lag
    n_months    INTEGER,                -- sample size behind it
    curve       TEXT,                   -- JSON list of r at lags 0..8
    confidence  TEXT,                   -- strong | weak | noise
    pricetype   TEXT,                   -- which series the curve describes
    unit        TEXT,
    PRIMARY KEY (market, commodity)
);

CREATE TABLE IF NOT EXISTS meta (
    key         TEXT PRIMARY KEY,
    value       TEXT
);
"""


def connect(path=None, setup=True):
    """Open the database, creating the schema if needed.

    The API passes setup=False: it only reads, and re-running seven DDL
    statements on every request cost more than the queries did.
    """
    path = Path(path) if path else DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    if setup:
        conn.executescript(SCHEMA)
        migrate(conn)
    return conn


def migrate(conn):
    """Add columns that CREATE TABLE IF NOT EXISTS cannot add to a live file.

    The database is tens of megabytes and takes nights of rate-limited calls to
    rebuild, so schema changes have to reach an existing copy rather than
    expecting a fresh one.
    """
    have = {r["name"] for r in conn.execute("PRAGMA table_info(lags)")}
    for column in ("pricetype", "unit"):
        if column not in have:
            conn.execute(f"ALTER TABLE lags ADD COLUMN {column} TEXT")
    conn.commit()


def set_meta(conn, key, value):
    conn.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, str(value)))


def get_meta(conn, key, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default
