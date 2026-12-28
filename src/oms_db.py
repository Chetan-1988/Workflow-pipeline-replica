"""The OMS database (SQLite).

Tables:
  orders       one row per order
  order_media  one row per media type inside an order
  publishers   publishers used by the Standard product (with deal IDs)
  campaigns    one campaign per media type of an order
  line_items   the line items inside each campaign
  dsp_pushes   which orders were pushed to the DSP
  audit_log    a diary of everything that happens
"""
import os
import sqlite3
from datetime import datetime, timezone

# Setting kept out of the code: change the database location by setting
# the environment variable OMS_DB_PATH. Default is data/oms.db
DB_PATH = os.environ.get("OMS_DB_PATH", os.path.join("data", "oms.db"))


class SchemaOutOfDate(Exception):
    """The database file was made by an older version of the project."""


SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    order_id              TEXT PRIMARY KEY,
    advertiser            TEXT NOT NULL,
    dsp                   TEXT NOT NULL,
    flight_start          TEXT NOT NULL,
    flight_end            TEXT NOT NULL,
    flight_days           INTEGER NOT NULL,
    total_impressions     INTEGER NOT NULL,
    cpm                   NUMERIC NOT NULL,
    total_budget          NUMERIC NOT NULL,
    frequency_cap_per_day NUMERIC NOT NULL,
    audience_targeting    TEXT NOT NULL,
    geo_targeting         TEXT NOT NULL,
    status                TEXT NOT NULL DEFAULT 'RECEIVED',
    source_file           TEXT,
    loaded_at             TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS order_media (
    order_id   TEXT NOT NULL REFERENCES orders(order_id),
    media_type TEXT NOT NULL,
    product    TEXT NOT NULL,
    pct        REAL NOT NULL,
    PRIMARY KEY (order_id, media_type)
);

CREATE TABLE IF NOT EXISTS publishers (
    product    TEXT NOT NULL DEFAULT 'Standard',
    name       TEXT NOT NULL,
    deal_id    TEXT NOT NULL,
    active     INTEGER NOT NULL DEFAULT 1,
    sort_order INTEGER NOT NULL,
    pct        REAL,
    cpm        REAL,
    PRIMARY KEY (product, name)
);

CREATE TABLE IF NOT EXISTS products (
    name TEXT PRIMARY KEY,
    type TEXT NOT NULL  -- 'Standard' or 'OpenExchange'
);

CREATE TABLE IF NOT EXISTS product_settings (
    product       TEXT PRIMARY KEY,
    frequency_cap INTEGER,
    audience      TEXT
);

CREATE TABLE IF NOT EXISTS campaigns (
    campaign_pk     INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id        TEXT NOT NULL REFERENCES orders(order_id),
    name            TEXT NOT NULL UNIQUE,
    media_type      TEXT NOT NULL,
    product         TEXT NOT NULL,
    share_pct       REAL NOT NULL,
    impressions     INTEGER NOT NULL,
    budget          NUMERIC NOT NULL,
    status          TEXT NOT NULL DEFAULT 'READY',
    dsp_campaign_id TEXT,
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS line_items (
    line_item_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id              TEXT NOT NULL REFERENCES orders(order_id),
    campaign_pk           INTEGER NOT NULL REFERENCES campaigns(campaign_pk),
    name                  TEXT NOT NULL UNIQUE,
    media_type            TEXT NOT NULL,
    product               TEXT NOT NULL,
    variant               TEXT NOT NULL,
    publisher             TEXT,
    deal_id               TEXT,
    audience_targeting    TEXT,
    frequency_cap_per_day NUMERIC NOT NULL,
    impressions           INTEGER NOT NULL,
    budget                NUMERIC NOT NULL,
    daily_impressions     NUMERIC NOT NULL,
    daily_budget          NUMERIC NOT NULL,
    flight_start          TEXT NOT NULL,
    flight_end            TEXT NOT NULL,
    status                TEXT NOT NULL DEFAULT 'READY',
    dsp_line_item_id      TEXT,
    created_at            TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dsp_pushes (
    order_id          TEXT PRIMARY KEY REFERENCES orders(order_id),
    dsp_advertiser_id TEXT NOT NULL,
    pushed_at         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    logged_at TEXT NOT NULL,
    order_id  TEXT,
    event     TEXT NOT NULL,
    detail    TEXT
);
"""

# Starting list for product 2 (Standard). Stored in the database table
# "publishers", so it can be changed later without touching the code.
# The deal IDs are made-up placeholders.
DEFAULT_PUBLISHERS = [
    ("Netflix", "DEAL-NETFLIX-001"),
    ("Hulu", "DEAL-HULU-001"),
    ("Fubo", "DEAL-FUBO-001"),
    ("Philo", "DEAL-PHILO-001"),
]


def _seed_publishers(conn):
    """Fill the publishers table the first time only."""
    count = conn.execute("SELECT COUNT(*) FROM publishers").fetchone()[0]
    if count == 0:
        with conn:
            for position, (name, deal_id) in enumerate(DEFAULT_PUBLISHERS, start=1):
                conn.execute(
                    "INSERT INTO publishers (name, deal_id, active, sort_order) VALUES (?, ?, 1, ?)",
                    (name, deal_id, position),
                )


def _add_publisher_columns(conn):
    """Add pct and cpm to a database made before the Products page.
    Empty pct means equal split; empty cpm means use the order CPM."""
    columns = [row[1] for row in conn.execute("PRAGMA table_info(publishers)")]
    for column in ("pct", "cpm"):
        if column not in columns:
            with conn:
                conn.execute(f"ALTER TABLE publishers ADD COLUMN {column} REAL")


def _add_audience_column(conn):
    columns = [row[1] for row in conn.execute("PRAGMA table_info(product_settings)")]
    if "audience" not in columns:
        with conn:
            conn.execute("ALTER TABLE product_settings ADD COLUMN audience TEXT")


def _add_publisher_product(conn):
    """Older databases had one publisher list; it becomes Standard's list."""
    columns = [row[1] for row in conn.execute("PRAGMA table_info(publishers)")]
    if "product" not in columns:
        create = SCHEMA[SCHEMA.index("CREATE TABLE IF NOT EXISTS publishers"):]
        create = create[:create.index(");") + 2]
        conn.executescript(
            "BEGIN; ALTER TABLE publishers RENAME TO publishers_old;" + create +
            "INSERT INTO publishers (name, deal_id, active, sort_order, pct, cpm) "
            "SELECT name, deal_id, active, sort_order, pct, cpm FROM publishers_old;"
            "DROP TABLE publishers_old; COMMIT;")


def _seed_products(conn):
    """First time only, so a deleted product or publisher stays deleted."""
    if conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0:
        _seed_publishers(conn)
        with conn:
            conn.executemany("INSERT INTO products (name, type) VALUES (?, ?)",
                             [("OpenExchange", "OpenExchange"), ("Standard", "Standard")])


def product_types(conn):
    """{product name: type}"""
    return dict(conn.execute("SELECT name, type FROM products ORDER BY rowid").fetchall())


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _check_schema(conn, path):
    """Stop with a clear message if the file comes from an older version."""
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'line_items'"
    ).fetchone()
    if exists:
        columns = [row[1] for row in conn.execute("PRAGMA table_info(line_items)")]
        if "campaign_pk" not in columns:
            conn.close()
            raise SchemaOutOfDate(
                f"The database file {path} was made by an older version of the project. "
                f"Close all pages, delete that file (and data\\dsp.db), then run again."
            )


def connect(db_path=None):
    """Open the database (creating the file and tables if needed)."""
    path = db_path or DB_PATH
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    _check_schema(conn, path)
    conn.executescript(SCHEMA)
    _add_publisher_columns(conn)
    _add_audience_column(conn)
    _add_publisher_product(conn)
    _seed_products(conn)
    return conn


def log_event(conn, order_id, event, detail=""):
    with conn:
        conn.execute(
            "INSERT INTO audit_log (logged_at, order_id, event, detail) VALUES (?, ?, ?, ?)",
            (_now(), order_id, event, detail),
        )


def add_order(conn, order, source_file=""):
    """Save one validated order. Returns (True/False, message).
    An Order ID that already exists is refused, never overwritten."""
    order_id = order["order_id"]

    exists = conn.execute("SELECT 1 FROM orders WHERE order_id = ?", (order_id,)).fetchone()
    if exists:
        message = f"Order {order_id} already exists in the database, so it was refused"
        log_event(conn, order_id, "ORDER_REFUSED_DUPLICATE", message)
        return False, message

    media = order["media"]
    pcts = [m["pct"] for m in media]
    if all(p is None for p in pcts):          # blank % means equal split
        pcts = [1 / len(media)] * len(media)

    days = (order["flight_end"] - order["flight_start"]).days + 1
    impressions = int(order["total_impressions"])
    budget = round(impressions / 1000 * order["cpm"], 2)

    try:
        with conn:  # all-or-nothing: if anything fails, nothing is saved
            conn.execute(
                """INSERT INTO orders (order_id, advertiser, dsp, flight_start, flight_end,
                       flight_days, total_impressions, cpm, total_budget, frequency_cap_per_day,
                       audience_targeting, geo_targeting, status, source_file, loaded_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'RECEIVED', ?, ?)""",
                (order_id, order["advertiser"], order["dsp"],
                 order["flight_start"].isoformat(), order["flight_end"].isoformat(),
                 days, impressions, order["cpm"], budget, order["frequency_cap_per_day"] or 0,  # 0 = left empty
                 order["audience_targeting"] or "", order["geo_targeting"], source_file, _now()),
            )
            for m, pct in zip(media, pcts):
                conn.execute(
                    "INSERT INTO order_media (order_id, media_type, product, pct) VALUES (?, ?, ?, ?)",
                    (order_id, m["type"], m["product"], pct),
                )
            conn.execute(
                "INSERT INTO audit_log (logged_at, order_id, event, detail) VALUES (?, ?, ?, ?)",
                (_now(), order_id, "ORDER_LOADED",
                 f"{len(media)} media type(s), budget {budget:,.2f} USD, from {source_file}"),
            )
    except sqlite3.Error as err:
        message = f"Order {order_id} could not be saved: {err}"
        log_event(conn, order_id, "ORDER_SAVE_FAILED", message)
        return False, message

    return True, f"Order {order_id} saved (budget {budget:,.2f} USD)"


def show_all(conn):
    """Print the orders and the audit log in a readable way."""
    orders = conn.execute("SELECT * FROM orders ORDER BY loaded_at, order_id").fetchall()
    print(f"ORDERS ({len(orders)})")
    for o in orders:
        print(f"  {o['order_id']} | {o['advertiser']} | {o['dsp']} | {o['status']}")
        print(f"    {o['flight_start']} to {o['flight_end']} ({o['flight_days']} days)")
        print(f"    {o['total_impressions']:,} impressions x CPM {o['cpm']} = budget {o['total_budget']:,.2f} USD")
        print(f"    freq cap/day {o['frequency_cap_per_day']} | audience: {o['audience_targeting']} | geo: {o['geo_targeting']}")
        for m in conn.execute("SELECT * FROM order_media WHERE order_id = ? ORDER BY rowid", (o["order_id"],)):
            print(f"    - {m['media_type']} / {m['product']} / {m['pct'] * 100:.2f}%")
    log = conn.execute("SELECT * FROM audit_log ORDER BY id").fetchall()
    print(f"\nAUDIT LOG ({len(log)})")
    for row in log:
        print(f"  {row['logged_at']} | order {row['order_id']} | {row['event']} | {row['detail']}")
