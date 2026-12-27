"""Bidmunk DSP: a pretend DSP (demand-side platform), practice replica.

Pages (http://localhost:5003)
  /                        Advertisers
  /advertisers/<id>        the orders of one advertiser
  /orders/<id>             the campaigns inside one order
  /campaigns/<id>          the line items inside one campaign
  /inventory               publishers and deal IDs in use
  /creatives               creative library (placeholder for now)
  /search?q=...            search everything (names and IDs)
API
  POST /api/orders         the OMS sends an order with its campaigns and line items here
  GET  /api/orders         JSON list of everything the DSP holds
  GET  /api/orders/<id>    one order

It keeps its OWN database file (data/dsp.db), separate from the OMS,
because a real DSP never shares a database with the OMS.

Settings (kept out of the code, change with environment variables):
  DSP_DB_PATH  default data/dsp.db
  DSP_PORT     default 5003

Usage:
  python src\\mock_dsp.py            start the DSP
  python src\\mock_dsp.py --demo     start it with one made-up demo order loaded
"""
import os
import sqlite3
import sys
from datetime import datetime, timezone

from flask import Flask, jsonify, redirect, render_template_string, request

DB_PATH = os.environ.get("DSP_DB_PATH", os.path.join("data", "dsp.db"))
PORT = int(os.environ.get("DSP_PORT", "5003"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS dsp_advertisers (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    advertiser_id TEXT UNIQUE,
    name          TEXT UNIQUE NOT NULL,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dsp_orders (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id          TEXT UNIQUE NOT NULL,
    advertiser_id     TEXT NOT NULL REFERENCES dsp_advertisers(advertiser_id),
    name              TEXT NOT NULL,
    dsp               TEXT,
    flight_start      TEXT NOT NULL,
    flight_end        TEXT NOT NULL,
    total_budget      NUMERIC NOT NULL,
    total_impressions INTEGER NOT NULL,
    status            TEXT NOT NULL,
    created_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dsp_campaigns (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id  TEXT UNIQUE,
    order_id     TEXT NOT NULL REFERENCES dsp_orders(order_id),
    name         TEXT NOT NULL,
    media_type   TEXT,
    product      TEXT,
    flight_start TEXT,
    flight_end   TEXT,
    budget       NUMERIC NOT NULL,
    impressions  INTEGER NOT NULL,
    status       TEXT NOT NULL,
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dsp_line_items (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    line_item_id          TEXT UNIQUE,
    campaign_id           TEXT NOT NULL REFERENCES dsp_campaigns(campaign_id),
    name                  TEXT NOT NULL,
    media_type            TEXT,
    product               TEXT,
    variant               TEXT,
    publisher             TEXT,
    deal_id               TEXT,
    audience_targeting    TEXT,
    frequency_cap_per_day NUMERIC,
    impressions           INTEGER NOT NULL,
    budget                NUMERIC NOT NULL,
    flight_start          TEXT,
    flight_end            TEXT,
    status                TEXT NOT NULL,
    delivered_impressions INTEGER NOT NULL DEFAULT 0,
    spend                 NUMERIC NOT NULL DEFAULT 0
);
"""

app = Flask(__name__)


class SchemaOutOfDate(Exception):
    """The database file was made by an older version of the project."""


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def get_conn():
    folder = os.path.dirname(DB_PATH)
    if folder:
        os.makedirs(folder, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    old = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'dsp_campaigns'"
    ).fetchone()
    if old:
        columns = [r[1] for r in conn.execute("PRAGMA table_info(dsp_campaigns)")]
        if "order_id" not in columns:
            conn.close()
            raise SchemaOutOfDate(
                f"The DSP database file {DB_PATH} was made by an older version of the project. "
                f"Close all pages, delete that file (and data\\oms.db), then run again."
            )
    conn.executescript(SCHEMA)
    return conn


# ---------------------------------------------------------------- checking
def _bad_number(value, allow_zero=False):
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return True
    return value < 0 if allow_zero else value <= 0


def check_payload(data):
    """Return a list of problems with the incoming order (empty = fine)."""
    if not isinstance(data, dict):
        return ["Request body must be a JSON object"]
    problems = []
    for field in ("order_id", "advertiser", "flight_start", "flight_end"):
        if not data.get(field):
            problems.append(f"'{field}' is missing")
    for field in ("total_budget", "total_impressions"):
        if _bad_number(data.get(field)):
            problems.append(f"'{field}' must be a positive number")

    campaigns = data.get("campaigns")
    if not isinstance(campaigns, list) or not campaigns:
        problems.append("'campaigns' must be a list with at least one campaign")
        return problems

    names = set()
    for c_pos, campaign in enumerate(campaigns, start=1):
        if not isinstance(campaign, dict):
            problems.append(f"Campaign {c_pos} must be an object")
            continue
        c_name = campaign.get("name")
        if not c_name:
            problems.append(f"Campaign {c_pos}: 'name' is missing")
        elif c_name in names:
            problems.append(f"Name '{c_name}' is used more than once")
        else:
            names.add(c_name)
        items = campaign.get("line_items")
        if not isinstance(items, list) or not items:
            problems.append(f"Campaign {c_pos}: 'line_items' must be a list with at least one line item")
            continue
        for l_pos, item in enumerate(items, start=1):
            if not isinstance(item, dict):
                problems.append(f"Campaign {c_pos}, line item {l_pos} must be an object")
                continue
            name = item.get("name")
            if not name:
                problems.append(f"Campaign {c_pos}, line item {l_pos}: 'name' is missing")
            elif name in names:
                problems.append(f"Name '{name}' is used more than once")
            else:
                names.add(name)
            imps = item.get("impressions")
            if not isinstance(imps, int) or isinstance(imps, bool) or imps <= 0:
                problems.append(f"Campaign {c_pos}, line item {l_pos}: 'impressions' must be a positive whole number")
            if _bad_number(item.get("budget"), allow_zero=True):
                problems.append(f"Campaign {c_pos}, line item {l_pos}: 'budget' must be a number, 0 or more")
    return problems


# ---------------------------------------------------------------- saving
def insert_order(conn, data):
    """Save an order with its campaigns and line items, and hand out the DSP's own IDs."""
    with conn:
        advertiser = conn.execute(
            "SELECT advertiser_id FROM dsp_advertisers WHERE name = ?", (data["advertiser"],)
        ).fetchone()
        if advertiser:
            advertiser_id = advertiser["advertiser_id"]
        else:
            cursor = conn.execute(
                "INSERT INTO dsp_advertisers (name, created_at) VALUES (?, ?)", (data["advertiser"], _now())
            )
            advertiser_id = f"ADV-{300000 + cursor.lastrowid}"
            conn.execute("UPDATE dsp_advertisers SET advertiser_id = ? WHERE id = ?",
                         (advertiser_id, cursor.lastrowid))

        order_id = str(data["order_id"])
        conn.execute(
            """INSERT INTO dsp_orders (order_id, advertiser_id, name, dsp, flight_start, flight_end,
                   total_budget, total_impressions, status, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'SCHEDULED', ?)""",
            (order_id, advertiser_id, data.get("name") or f"{data['advertiser']}_{order_id}", data.get("dsp"),
             data["flight_start"], data["flight_end"], data["total_budget"], data["total_impressions"], _now()),
        )

        created_campaigns = []
        for campaign in data["campaigns"]:
            cursor = conn.execute(
                """INSERT INTO dsp_campaigns (order_id, name, media_type, product, flight_start, flight_end,
                       budget, impressions, status, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'SCHEDULED', ?)""",
                (order_id, campaign["name"], campaign.get("media_type"), campaign.get("product"),
                 campaign.get("flight_start") or data["flight_start"], campaign.get("flight_end") or data["flight_end"],
                 campaign.get("budget") or sum(i["budget"] for i in campaign["line_items"]),
                 campaign.get("impressions") or sum(i["impressions"] for i in campaign["line_items"]), _now()),
            )
            campaign_id = f"CMP-{100000 + cursor.lastrowid}"
            conn.execute("UPDATE dsp_campaigns SET campaign_id = ? WHERE id = ?", (campaign_id, cursor.lastrowid))

            created_items = []
            for item in campaign["line_items"]:
                cur = conn.execute(
                    """INSERT INTO dsp_line_items (campaign_id, name, media_type, product, variant, publisher,
                           deal_id, audience_targeting, frequency_cap_per_day, impressions, budget,
                           flight_start, flight_end, status)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'SCHEDULED')""",
                    (campaign_id, item["name"], item.get("media_type") or campaign.get("media_type"),
                     item.get("product") or campaign.get("product"), item.get("variant"), item.get("publisher"),
                     item.get("deal_id"), item.get("audience_targeting"), item.get("frequency_cap_per_day"),
                     item["impressions"], item["budget"],
                     item.get("flight_start") or data["flight_start"], item.get("flight_end") or data["flight_end"]),
                )
                line_item_id = f"LI-{500000 + cur.lastrowid}"
                conn.execute("UPDATE dsp_line_items SET line_item_id = ? WHERE id = ?", (line_item_id, cur.lastrowid))
                created_items.append({"name": item["name"], "line_item_id": line_item_id})
            created_campaigns.append({"name": campaign["name"], "campaign_id": campaign_id, "line_items": created_items})

    return {"order_id": order_id, "advertiser_id": advertiser_id, "campaigns": created_campaigns}


def order_ids(conn, order_id):
    """The IDs the DSP handed out for an order (used when the same order arrives twice)."""
    order = conn.execute("SELECT * FROM dsp_orders WHERE order_id = ?", (order_id,)).fetchone()
    if order is None:
        return None
    campaigns = []
    for c in conn.execute("SELECT * FROM dsp_campaigns WHERE order_id = ? ORDER BY id", (order_id,)):
        items = conn.execute("SELECT name, line_item_id FROM dsp_line_items WHERE campaign_id = ? ORDER BY id",
                             (c["campaign_id"],)).fetchall()
        campaigns.append({"name": c["name"], "campaign_id": c["campaign_id"],
                          "line_items": [{"name": i["name"], "line_item_id": i["line_item_id"]} for i in items]})
    return {"order_id": order_id, "advertiser_id": order["advertiser_id"], "campaigns": campaigns}


def order_as_dict(conn, order_id):
    order = conn.execute("SELECT * FROM dsp_orders WHERE order_id = ?", (order_id,)).fetchone()
    if order is None:
        return None
    result = dict(order)
    result["campaigns"] = []
    for c in conn.execute("SELECT * FROM dsp_campaigns WHERE order_id = ? ORDER BY id", (order_id,)):
        entry = dict(c)
        entry["line_items"] = [dict(i) for i in conn.execute(
            "SELECT * FROM dsp_line_items WHERE campaign_id = ? ORDER BY id", (c["campaign_id"],))]
        result["campaigns"].append(entry)
    return result


# ---------------------------------------------------------------- the API
@app.post("/api/orders")
def api_create_order():
    data = request.get_json(silent=True)
    problems = check_payload(data)
    if problems:
        return jsonify({"error": "The order was not accepted", "problems": problems}), 400

    conn = get_conn()
    existing = order_ids(conn, str(data["order_id"]))
    if existing:
        # Same order sent twice: never create a second copy.
        existing["error"] = f"Order {data['order_id']} already exists in the DSP"
        return jsonify(existing), 409

    created = insert_order(conn, data)
    created["status"] = "SCHEDULED"
    return jsonify(created), 201


@app.get("/api/orders")
def api_list_orders():
    conn = get_conn()
    ids = [r["order_id"] for r in conn.execute("SELECT order_id FROM dsp_orders ORDER BY id")]
    return jsonify([order_as_dict(conn, oid) for oid in ids])


@app.get("/api/orders/<order_id>")
def api_get_order(order_id):
    found = order_as_dict(get_conn(), order_id)
    if found is None:
        return jsonify({"error": f"Order {order_id} not found"}), 404
    return jsonify(found)


@app.get("/health")
def health():
    return jsonify({"status": "ok"})


# ---------------------------------------------------------------- the pages
@app.template_filter("num")
def _num(value):
    return f"{int(value or 0):,}"


@app.template_filter("money")
def _money(value):
    return f"{float(value or 0):,.2f}"


LAYOUT_TOP = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{ page_title }} - Bidmunk</title>
<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,%3Csvg%20xmlns%3D%22http%3A//www.w3.org/2000/svg%22%20width%3D%2260%22%20height%3D%2260%22%20viewBox%3D%220%200%20400%20400%22%20style%3D%22background%3A%233A4A5C%22%20role%3D%22img%22%20aria-label%3D%22Bidmunk%20chipmunk%20face%22%3E%3Crect%20width%3D%22400%22%20height%3D%22400%22%20fill%3D%22%233A4A5C%22/%3E%0A%3Cpath%20fill%3D%22%23FFFFFF%22%20d%3D%22M200%2090%20C272%2090%20316%20140%20322%20204%20C362%20228%20378%20268%20354%20302%20C328%20338%20280%20332%20256%20322%20C240%20350%20220%20362%20200%20362%20C180%20362%20160%20350%20144%20322%20C120%20332%2072%20338%2046%20302%20C22%20268%2038%20228%2078%20204%20C84%20140%20128%2090%20200%2090%20Z%22/%3E%0A%3Cpath%20d%3D%22M118%20150%20C84%20122%2070%2074%2092%2052%20C122%2040%20156%2070%20166%20112%20Z%22%20fill%3D%22%23FFFFFF%22/%3E%0A%3Cpath%20d%3D%22M116%20120%20C102%20100%2096%2078%20104%2068%20C122%2066%20140%2084%20146%20108%20Z%22%20fill%3D%22%233A4A5C%22/%3E%0A%3Cpath%20d%3D%22M166%20101%20C154%20116%20146%20132%20143%20150%20C156%20140%20168%20126%20178%20103%20Z%22%20fill%3D%22%233A4A5C%22/%3E%0A%3Cpath%20d%3D%22M108%20178%20C122%20150%20154%20146%20176%20164%20C154%20160%20128%20164%20108%20178%20Z%22%20fill%3D%22%233A4A5C%22/%3E%0A%3Cpath%20d%3D%22M50%20230%20C84%20214%20112%20214%20140%20232%20C110%20232%2086%20238%2066%20258%20Z%22%20fill%3D%22%233A4A5C%22/%3E%0A%3Cellipse%20cx%3D%22147%22%20cy%3D%22210%22%20rx%3D%2221%22%20ry%3D%2226%22%20fill%3D%22%233A4A5C%22/%3E%3Ccircle%20cx%3D%22154%22%20cy%3D%22200%22%20r%3D%228%22%20fill%3D%22%23FFFFFF%22/%3E%3Cg%20transform%3D%22matrix%28-1%200%200%201%20400%200%29%22%3E%3Cpath%20d%3D%22M118%20150%20C84%20122%2070%2074%2092%2052%20C122%2040%20156%2070%20166%20112%20Z%22%20fill%3D%22%23FFFFFF%22/%3E%0A%3Cpath%20d%3D%22M116%20120%20C102%20100%2096%2078%20104%2068%20C122%2066%20140%2084%20146%20108%20Z%22%20fill%3D%22%233A4A5C%22/%3E%0A%3Cpath%20d%3D%22M166%20101%20C154%20116%20146%20132%20143%20150%20C156%20140%20168%20126%20178%20103%20Z%22%20fill%3D%22%233A4A5C%22/%3E%0A%3Cpath%20d%3D%22M108%20178%20C122%20150%20154%20146%20176%20164%20C154%20160%20128%20164%20108%20178%20Z%22%20fill%3D%22%233A4A5C%22/%3E%0A%3Cpath%20d%3D%22M50%20230%20C84%20214%20112%20214%20140%20232%20C110%20232%2086%20238%2066%20258%20Z%22%20fill%3D%22%233A4A5C%22/%3E%0A%3Cellipse%20cx%3D%22147%22%20cy%3D%22210%22%20rx%3D%2221%22%20ry%3D%2226%22%20fill%3D%22%233A4A5C%22/%3E%3Ccircle%20cx%3D%22154%22%20cy%3D%22200%22%20r%3D%228%22%20fill%3D%22%23FFFFFF%22/%3E%3C/g%3E%0A%3Cpath%20d%3D%22M188%2093%20Q200%2090%20212%2093%20L204%20190%20Q200%20196%20196%20190%20Z%22%20fill%3D%22%233A4A5C%22/%3E%0A%3Cpath%20d%3D%22M181%20250%20Q200%20240%20219%20250%20Q214%20266%20200%20272%20Q186%20266%20181%20250%20Z%22%20fill%3D%22%233A4A5C%22/%3E%0A%3Cpath%20d%3D%22M200%20270%20V290%20M164%20280%20Q182%20302%20200%20290%20Q218%20302%20236%20280%22%20fill%3D%22none%22%20stroke%3D%22%233A4A5C%22%20stroke-width%3D%228%22%20stroke-linecap%3D%22round%22%20stroke-linejoin%3D%22round%22/%3E%0A%3Cpath%20d%3D%22M184%20296%20H216%20V320%20Q216%20326%20210%20326%20H190%20Q184%20326%20184%20320%20Z%20M200%20296%20V324%22%20fill%3D%22%23FFFFFF%22%20stroke%3D%22%233A4A5C%22%20stroke-width%3D%226%22%20stroke-linejoin%3D%22round%22/%3E%0A%3C/svg%3E">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Unbounded:wght@800&display=swap">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 48 48'%3E%3Crect width='48' height='48' rx='12' fill='%230F6B4A'/%3E%3Ccircle cx='24' cy='25' r='15' fill='%230B3D2A'/%3E%3Crect x='10' y='20' width='28' height='9' rx='4.5' fill='%23F8E6CC'/%3E%3Crect x='9' y='14.5' width='30' height='4' rx='2' fill='%2322C55E'/%3E%3C/svg%3E">
<style>
  :root {
    --bg:#F1F3F6; --card:#ffffff; --ink:#1C2733; --muted:#5f6b7a; --line:#dde2e8;
    --brand:#3A4A5C; --brand-soft:#e4e9ef; --head:#3A4A5C; --accent:#C8FF3D; --on-accent:#1C2733; --n:#3A4A5C;
    --ok:#067647; --ok-bg:#ecfdf3; --warn:#b54708; --warn-bg:#fffaeb;
  }
  @media (prefers-color-scheme: dark) {
    :root { --bg:#12171e; --card:#1b222c; --ink:#e8ecf1; --muted:#9aa6b4; --line:#303a47;
            --brand:#bccbdc; --brand-soft:#2a3543; --n:#dbe4ee;
            --ok:#47cd89; --ok-bg:#12332a; --warn:#fdb022; --warn-bg:#3a2a0d; }
  }
  * { box-sizing: border-box; }
  body { margin:0; background:var(--bg); color:var(--ink);
         font-family: "Segoe UI", system-ui, -apple-system, Arial, sans-serif; line-height:1.45; }
  a { color:var(--brand); }
  .top { background:var(--head); color:#fff; display:flex; flex-wrap:wrap; align-items:center; gap:0 28px;
         min-height:84px; padding:0 28px; position:sticky; top:0; z-index:5; }
  .brand { display:flex; align-items:center; gap:12px; text-decoration:none; height:84px; }
  .brand svg { display:block; }
  .wordmark { font-family:"Unbounded","Segoe UI",system-ui,sans-serif; font-weight:800; font-size:28px;
              letter-spacing:-0.035em; color:#fff; }
  .wordmark span { color:var(--accent); }
  .menu { display:flex; gap:28px; align-self:stretch; }
  .menu a { display:flex; align-items:center; color:#fff; text-decoration:none; font-size:15px;
            border-top:4px solid transparent; border-bottom:4px solid transparent; white-space:nowrap; }
  .menu a.on { font-weight:700; border-bottom-color:var(--accent); }
  .search { flex:1; min-width:220px; }
  .search input { width:100%; padding:10px 14px; border-radius:8px; border:0; font-size:14px;
                  background:#fff; color:#1C2733; }
  .search input::placeholder { color:#6b7684; }
  .content { padding:20px 28px 60px; min-width:0; }
  .crumbs { font-size:13px; color:var(--muted); margin-bottom:12px; }
  .crumbs a { text-decoration:none; }
  .crumbs .sep { margin:0 6px; }
  h2 { font-size:20px; margin:0 0 4px; }
  .lead { color:var(--muted); font-size:13px; margin:0 0 16px; }
  .stats { display:grid; grid-template-columns:repeat(auto-fit,minmax(170px,1fr)); gap:12px; margin-bottom:20px; }
  .stat { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:12px 16px; }
  .stat .label { color:var(--muted); font-size:12px; text-transform:uppercase; letter-spacing:.04em; }
  .stat .value { font-size:22px; font-weight:650; margin-top:2px; color:var(--n); }
  .card { background:var(--card); border:1px solid var(--line); border-radius:14px; margin-bottom:20px; overflow:hidden; }
  .card h3 { font-size:15px; margin:0; padding:14px 18px; border-bottom:1px solid var(--line); }
  .table-wrap { overflow-x:auto; }
  table { border-collapse:collapse; width:100%; font-size:13px; }
  th { text-align:left; color:var(--muted); font-weight:600; font-size:11px; text-transform:uppercase;
       letter-spacing:.04em; padding:10px 14px; border-bottom:1px solid var(--line); white-space:nowrap; }
  td { padding:10px 14px; border-bottom:1px solid var(--line); vertical-align:top; }
  tr:last-child td { border-bottom:0; }
  td.num, th.num { text-align:right; white-space:nowrap; }
  .id { font-family: Consolas, "Courier New", monospace; font-size:12px; white-space:nowrap; }
  .name { min-width:300px; word-break:break-word; }
  .muted { color:var(--muted); }
  .badge { font-size:11px; font-weight:600; padding:3px 9px; border-radius:99px; background:var(--brand-soft);
           color:var(--brand); display:inline-block; white-space:nowrap; }
  .badge.active { background:var(--ok-bg); color:var(--ok); }
  .grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(210px,1fr)); gap:12px 26px; padding:16px 18px; }
  .grid .k { color:var(--muted); font-size:12px; }
  .grid .v { font-weight:600; font-size:14px; }
  .empty { background:var(--card); border:1px dashed var(--line); border-radius:14px; padding:46px 24px;
           text-align:center; color:var(--muted); }
  .empty h2 { color:var(--ink); font-size:18px; margin:0 0 6px; }
  button { background:var(--accent); color:var(--on-accent); border:0; border-radius:8px; padding:12px 18px; font-size:14px;
           font-weight:700; cursor:pointer; }
  @media (max-width: 860px) {
    .top { padding:0 16px; gap:0 16px; position:static; }
    .brand { flex:1; }
    .menu { order:2; width:100%; height:48px; gap:22px; overflow-x:auto; }
    .search { order:3; flex-basis:100%; padding:8px 0 12px; }
    .content { padding:16px 14px 48px; }
  }
</style>
</head>
<body>
<header class="top">
  <a class="brand" href="/" aria-label="Bidmunk home">
<svg xmlns="http://www.w3.org/2000/svg" width="60" height="60" viewBox="0 0 400 400" role="img" aria-label="Bidmunk chipmunk face">
<path fill="#FFFFFF" d="M200 90 C272 90 316 140 322 204 C362 228 378 268 354 302 C328 338 280 332 256 322 C240 350 220 362 200 362 C180 362 160 350 144 322 C120 332 72 338 46 302 C22 268 38 228 78 204 C84 140 128 90 200 90 Z"/>
<path d="M118 150 C84 122 70 74 92 52 C122 40 156 70 166 112 Z" fill="#FFFFFF"/>
<path d="M116 120 C102 100 96 78 104 68 C122 66 140 84 146 108 Z" fill="#3A4A5C"/>
<path d="M166 101 C154 116 146 132 143 150 C156 140 168 126 178 103 Z" fill="#3A4A5C"/>
<path d="M108 178 C122 150 154 146 176 164 C154 160 128 164 108 178 Z" fill="#3A4A5C"/>
<path d="M50 230 C84 214 112 214 140 232 C110 232 86 238 66 258 Z" fill="#3A4A5C"/>
<ellipse cx="147" cy="210" rx="21" ry="26" fill="#3A4A5C"/><circle cx="154" cy="200" r="8" fill="#FFFFFF"/><g transform="matrix(-1 0 0 1 400 0)"><path d="M118 150 C84 122 70 74 92 52 C122 40 156 70 166 112 Z" fill="#FFFFFF"/>
<path d="M116 120 C102 100 96 78 104 68 C122 66 140 84 146 108 Z" fill="#3A4A5C"/>
<path d="M166 101 C154 116 146 132 143 150 C156 140 168 126 178 103 Z" fill="#3A4A5C"/>
<path d="M108 178 C122 150 154 146 176 164 C154 160 128 164 108 178 Z" fill="#3A4A5C"/>
<path d="M50 230 C84 214 112 214 140 232 C110 232 86 238 66 258 Z" fill="#3A4A5C"/>
<ellipse cx="147" cy="210" rx="21" ry="26" fill="#3A4A5C"/><circle cx="154" cy="200" r="8" fill="#FFFFFF"/></g>
<path d="M188 93 Q200 90 212 93 L204 190 Q200 196 196 190 Z" fill="#3A4A5C"/>
<path d="M181 250 Q200 240 219 250 Q214 266 200 272 Q186 266 181 250 Z" fill="#3A4A5C"/>
<path d="M200 270 V290 M164 280 Q182 302 200 290 Q218 302 236 280" fill="none" stroke="#3A4A5C" stroke-width="8" stroke-linecap="round" stroke-linejoin="round"/>
<path d="M184 296 H216 V320 Q216 326 210 326 H190 Q184 326 184 320 Z M200 296 V324" fill="#FFFFFF" stroke="#3A4A5C" stroke-width="6" stroke-linejoin="round"/>
</svg>
    <span class="wordmark">bid<span>munk</span></span>
  </a>
  <nav class="menu">
    <a class="{{ 'on' if nav == 'adv' else '' }}" href="/">Advertisers</a>
    <a class="{{ 'on' if nav == 'inv' else '' }}" href="/inventory">Inventory</a>
    <a class="{{ 'on' if nav == 'cre' else '' }}" href="/creatives">Creatives</a>
  </nav>
  <form class="search" action="/search" method="get">
    <input type="search" name="q" value="{{ q }}" placeholder="Search names or IDs" aria-label="Search">
  </form>
  <button onclick="location.reload()">Refresh</button>
</header>
<div class="shell">
  <main class="content">
  {% if crumbs %}
  <div class="crumbs">
    {% for label, url in crumbs %}{% if url %}<a href="{{ url }}">{{ label }}</a>{% else %}{{ label }}{% endif %}{% if not loop.last %}<span class="sep">&rsaquo;</span>{% endif %}{% endfor %}
  </div>
  {% endif %}
"""

LAYOUT_BOTTOM = """
  </main>
</div>
</body>
</html>
"""

HOME_BODY = """
<h2>Advertisers</h2>
<p class="lead">Open an advertiser to see its orders, then an order to see its campaigns, then a campaign to see its line items.</p>
<section class="stats">
  <div class="stat"><div class="label">Advertisers</div><div class="value">{{ stats.advertisers }}</div></div>
  <div class="stat"><div class="label">Orders</div><div class="value">{{ stats.orders }}</div></div>
  <div class="stat"><div class="label">Campaigns</div><div class="value">{{ stats.campaigns }}</div></div>
  <div class="stat"><div class="label">Line items</div><div class="value">{{ stats.line_items }}</div></div>
  <div class="stat"><div class="label">Total budget (USD)</div><div class="value">{{ stats.budget|money }}</div></div>
</section>
{% if not advertisers %}
<div class="empty"><h2>No advertisers yet</h2><div>Orders pushed from the OMS will appear here, grouped by advertiser.</div></div>
{% else %}
<div class="card"><div class="table-wrap"><table>
  <thead><tr><th>Advertiser</th><th>ID</th><th class="num">Orders</th><th class="num">Campaigns</th>
    <th class="num">Line items</th><th class="num">Budget (USD)</th><th class="num">Impressions</th></tr></thead>
  <tbody>
  {% for a in advertisers %}
  <tr>
    <td><a href="/advertisers/{{ a.advertiser_id|urlencode }}"><b>{{ a.name }}</b></a></td>
    <td class="id">{{ a.advertiser_id }}</td>
    <td class="num">{{ a.orders }}</td><td class="num">{{ a.campaigns }}</td><td class="num">{{ a.line_items }}</td>
    <td class="num">{{ a.budget|money }}</td><td class="num">{{ a.impressions|num }}</td>
  </tr>
  {% endfor %}
  </tbody></table></div></div>
{% endif %}
"""

ADVERTISER_BODY = """
<h2>{{ adv.name }} <span class="badge">{{ adv.advertiser_id }}</span></h2>
<p class="lead">Orders pushed for this advertiser.</p>
<div class="card"><div class="table-wrap"><table>
  <thead><tr><th>Order ID</th><th>Name</th><th>Flight</th><th class="num">Campaigns</th>
    <th class="num">Budget (USD)</th><th class="num">Impressions</th><th>Status</th><th>Received</th></tr></thead>
  <tbody>
  {% for o in orders %}
  <tr>
    <td class="id"><a href="/orders/{{ o.order_id|urlencode }}">{{ o.order_id }}</a></td>
    <td class="name">{{ o.name }}</td>
    <td style="white-space:nowrap">{{ o.flight_start }} to {{ o.flight_end }}</td>
    <td class="num">{{ o.campaigns }}</td>
    <td class="num">{{ o.total_budget|money }}</td><td class="num">{{ o.total_impressions|num }}</td>
    <td><span class="badge">{{ o.status }}</span></td>
    <td style="white-space:nowrap">{{ o.created_at }}</td>
  </tr>
  {% endfor %}
  </tbody></table></div></div>
"""

ORDER_BODY = """
<h2>Order {{ o.order_id }} <span class="badge">{{ o.status }}</span></h2>
<p class="lead">{{ o.name }}</p>
<div class="card"><div class="grid">
  <div><div class="k">Advertiser</div><div class="v"><a href="/advertisers/{{ adv.advertiser_id|urlencode }}">{{ adv.name }}</a></div></div>
  <div><div class="k">Flight</div><div class="v">{{ o.flight_start }} to {{ o.flight_end }}</div></div>
  <div><div class="k">Total budget (USD)</div><div class="v">{{ o.total_budget|money }}</div></div>
  <div><div class="k">Total impressions</div><div class="v">{{ o.total_impressions|num }}</div></div>
  <div><div class="k">Received</div><div class="v">{{ o.created_at }}</div></div>
</div></div>
<div class="card"><h3>Campaigns ({{ campaigns|length }})</h3><div class="table-wrap"><table>
  <thead><tr><th>Campaign</th><th>ID</th><th>Media</th><th>Product</th><th class="num">Line items</th>
    <th class="num">Budget (USD)</th><th class="num">Impressions</th><th>Status</th></tr></thead>
  <tbody>
  {% for c in campaigns %}
  <tr>
    <td class="name"><a href="/campaigns/{{ c.campaign_id|urlencode }}">{{ c.name }}</a></td>
    <td class="id">{{ c.campaign_id }}</td><td>{{ c.media_type }}</td><td>{{ c.product }}</td>
    <td class="num">{{ c.line_items }}</td>
    <td class="num">{{ c.budget|money }}</td><td class="num">{{ c.impressions|num }}</td>
    <td><span class="badge">{{ c.status }}</span></td>
  </tr>
  {% endfor %}
  </tbody></table></div></div>
"""

CAMPAIGN_BODY = """
<h2>{{ c.name }} <span class="badge">{{ c.campaign_id }}</span></h2>
<p class="lead">{{ c.media_type }} &middot; {{ c.product }}</p>
<div class="card"><div class="grid">
  <div><div class="k">Order</div><div class="v"><a href="/orders/{{ o.order_id|urlencode }}">{{ o.order_id }}</a></div></div>
  <div><div class="k">Advertiser</div><div class="v"><a href="/advertisers/{{ adv.advertiser_id|urlencode }}">{{ adv.name }}</a></div></div>
  <div><div class="k">Flight</div><div class="v">{{ c.flight_start }} to {{ c.flight_end }}</div></div>
  <div><div class="k">Budget (USD)</div><div class="v">{{ c.budget|money }}</div></div>
  <div><div class="k">Impressions</div><div class="v">{{ c.impressions|num }}</div></div>
  <div><div class="k">Status</div><div class="v">{{ c.status }}</div></div>
</div></div>
<div class="card"><h3>Line items ({{ items|length }})</h3><div class="table-wrap"><table>
  <thead><tr><th>Line item ID</th><th>Name</th><th>Inventory</th><th>Audience</th><th class="num">Freq cap/day</th>
    <th class="num">Impressions</th><th class="num">Budget (USD)</th><th class="num">Delivered</th>
    <th class="num">Spend</th><th>Status</th></tr></thead>
  <tbody>
  {% for li in items %}
  <tr>
    <td class="id">{{ li.line_item_id }}</td>
    <td class="name">{{ li.name }}</td>
    <td>{% if li.deal_id %}{{ li.publisher }}<div class="id muted">{{ li.deal_id }}</div>{% else %}<span class="muted">Open exchange</span>{% endif %}</td>
    <td>{% if li.audience_targeting %}{{ li.audience_targeting }}{% else %}<span class="muted">None</span>{% endif %}</td>
    <td class="num">{{ li.frequency_cap_per_day }}</td>
    <td class="num">{{ li.impressions|num }}</td><td class="num">{{ li.budget|money }}</td>
    <td class="num">{{ li.delivered_impressions|num }}</td><td class="num">{{ li.spend|money }}</td>
    <td><span class="badge">{{ li.status }}</span></td>
  </tr>
  {% endfor %}
  </tbody></table></div></div>
"""

INVENTORY_BODY = """
<h2>Inventory</h2>
<p class="lead">Publishers and deal IDs that line items are currently set up to buy.</p>
{% if not rows %}
<div class="empty"><h2>No inventory in use yet</h2><div>Inventory appears here once orders are pushed from the OMS.</div></div>
{% else %}
<div class="card"><div class="table-wrap"><table>
  <thead><tr><th>Publisher</th><th>Deal ID</th><th class="num">Line items</th><th class="num">Impressions</th><th class="num">Budget (USD)</th></tr></thead>
  <tbody>
  {% for r in rows %}
  <tr>
    <td>{% if r.deal_id %}<b>{{ r.publisher }}</b>{% else %}<span class="muted">Open exchange (no deal)</span>{% endif %}</td>
    <td class="id">{{ r.deal_id or '-' }}</td>
    <td class="num">{{ r.line_items }}</td><td class="num">{{ r.impressions|num }}</td><td class="num">{{ r.budget|money }}</td>
  </tr>
  {% endfor %}
  </tbody></table></div></div>
{% endif %}
"""

CREATIVES_BODY = """
<h2>Creatives</h2>
<p class="lead">The creative library.</p>
<div class="empty"><h2>No creatives yet</h2>
  <div>This page is a placeholder. In a later step you will be able to add creatives here and attach them to line items.</div></div>
"""

SEARCH_BODY = """
<h2>Search results</h2>
<p class="lead">{% if total %}{{ total }} result(s) for &ldquo;{{ q }}&rdquo;{% else %}Nothing found for &ldquo;{{ q }}&rdquo;. Try part of a name or an ID such as CMP-100001.{% endif %}</p>

{% if r.advertisers %}<div class="card"><h3>Advertisers ({{ r.advertisers|length }})</h3><div class="table-wrap"><table><tbody>
  {% for a in r.advertisers %}<tr><td><a href="/advertisers/{{ a.advertiser_id|urlencode }}"><b>{{ a.name }}</b></a></td><td class="id">{{ a.advertiser_id }}</td></tr>{% endfor %}
</tbody></table></div></div>{% endif %}

{% if r.orders %}<div class="card"><h3>Orders ({{ r.orders|length }})</h3><div class="table-wrap"><table><tbody>
  {% for o in r.orders %}<tr><td class="id"><a href="/orders/{{ o.order_id|urlencode }}">{{ o.order_id }}</a></td><td class="name">{{ o.name }}</td><td class="muted">{{ o.advertiser }}</td></tr>{% endfor %}
</tbody></table></div></div>{% endif %}

{% if r.campaigns %}<div class="card"><h3>Campaigns ({{ r.campaigns|length }})</h3><div class="table-wrap"><table><tbody>
  {% for c in r.campaigns %}<tr><td class="name"><a href="/campaigns/{{ c.campaign_id|urlencode }}">{{ c.name }}</a></td><td class="id">{{ c.campaign_id }}</td><td class="muted">Order {{ c.order_id }}</td></tr>{% endfor %}
</tbody></table></div></div>{% endif %}

{% if r.line_items %}<div class="card"><h3>Line items ({{ r.line_items|length }})</h3><div class="table-wrap"><table><tbody>
  {% for l in r.line_items %}<tr><td class="id">{{ l.line_item_id }}</td><td class="name"><a href="/campaigns/{{ l.campaign_id|urlencode }}">{{ l.name }}</a></td><td class="muted">{{ l.publisher or '' }} {{ l.deal_id or '' }}</td></tr>{% endfor %}
</tbody></table></div></div>{% endif %}
"""

NOT_FOUND_BODY = """
<div class="empty"><h2>{{ what }} not found</h2><a href="/">Back to advertisers</a></div>
"""


def page(body, nav="adv", crumbs=None, page_title="Advertisers", status=200, **context):
    html = render_template_string(
        LAYOUT_TOP + body + LAYOUT_BOTTOM,
        nav=nav, crumbs=crumbs or [], page_title=page_title, q=request.args.get("q", ""), **context,
    )
    return html, status


@app.get("/")
def home():
    conn = get_conn()
    advertisers = conn.execute(
        """SELECT a.advertiser_id, a.name,
             (SELECT COUNT(*) FROM dsp_orders o WHERE o.advertiser_id = a.advertiser_id) AS orders,
             (SELECT COUNT(*) FROM dsp_campaigns c JOIN dsp_orders o ON o.order_id = c.order_id
                WHERE o.advertiser_id = a.advertiser_id) AS campaigns,
             (SELECT COUNT(*) FROM dsp_line_items l JOIN dsp_campaigns c ON c.campaign_id = l.campaign_id
                JOIN dsp_orders o ON o.order_id = c.order_id WHERE o.advertiser_id = a.advertiser_id) AS line_items,
             (SELECT COALESCE(SUM(total_budget), 0) FROM dsp_orders o WHERE o.advertiser_id = a.advertiser_id) AS budget,
             (SELECT COALESCE(SUM(total_impressions), 0) FROM dsp_orders o WHERE o.advertiser_id = a.advertiser_id) AS impressions
           FROM dsp_advertisers a ORDER BY a.name"""
    ).fetchall()
    stats = {
        "advertisers": len(advertisers),
        "orders": sum(a["orders"] for a in advertisers),
        "campaigns": sum(a["campaigns"] for a in advertisers),
        "line_items": sum(a["line_items"] for a in advertisers),
        "budget": sum(float(a["budget"]) for a in advertisers),
    }
    return page(HOME_BODY, nav="adv", page_title="Advertisers", advertisers=advertisers, stats=stats)


@app.get("/advertisers/<advertiser_id>")
def advertiser_page(advertiser_id):
    conn = get_conn()
    adv = conn.execute("SELECT * FROM dsp_advertisers WHERE advertiser_id = ?", (advertiser_id,)).fetchone()
    if adv is None:
        return page(NOT_FOUND_BODY, what="Advertiser", page_title="Not found", status=404)
    orders = conn.execute(
        """SELECT o.*, (SELECT COUNT(*) FROM dsp_campaigns c WHERE c.order_id = o.order_id) AS campaigns
           FROM dsp_orders o WHERE o.advertiser_id = ? ORDER BY o.id DESC""", (advertiser_id,)).fetchall()
    crumbs = [("Advertisers", "/"), (adv["name"], None)]
    return page(ADVERTISER_BODY, crumbs=crumbs, page_title=adv["name"], adv=adv, orders=orders)


@app.get("/orders/<order_id>")
def order_page(order_id):
    conn = get_conn()
    order = conn.execute("SELECT * FROM dsp_orders WHERE order_id = ?", (order_id,)).fetchone()
    if order is None:
        return page(NOT_FOUND_BODY, what="Order", page_title="Not found", status=404)
    adv = conn.execute("SELECT * FROM dsp_advertisers WHERE advertiser_id = ?", (order["advertiser_id"],)).fetchone()
    campaigns = conn.execute(
        """SELECT c.*, (SELECT COUNT(*) FROM dsp_line_items l WHERE l.campaign_id = c.campaign_id) AS line_items
           FROM dsp_campaigns c WHERE c.order_id = ? ORDER BY c.id""", (order_id,)).fetchall()
    crumbs = [("Advertisers", "/"), (adv["name"], f"/advertisers/{adv['advertiser_id']}"), (f"Order {order_id}", None)]
    return page(ORDER_BODY, crumbs=crumbs, page_title=f"Order {order_id}", o=order, adv=adv, campaigns=campaigns)


@app.get("/campaigns/<campaign_id>")
def campaign_page(campaign_id):
    conn = get_conn()
    campaign = conn.execute("SELECT * FROM dsp_campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone()
    if campaign is None:
        return page(NOT_FOUND_BODY, what="Campaign", page_title="Not found", status=404)
    order = conn.execute("SELECT * FROM dsp_orders WHERE order_id = ?", (campaign["order_id"],)).fetchone()
    adv = conn.execute("SELECT * FROM dsp_advertisers WHERE advertiser_id = ?", (order["advertiser_id"],)).fetchone()
    items = conn.execute("SELECT * FROM dsp_line_items WHERE campaign_id = ? ORDER BY id", (campaign_id,)).fetchall()
    crumbs = [("Advertisers", "/"), (adv["name"], f"/advertisers/{adv['advertiser_id']}"),
              (f"Order {order['order_id']}", f"/orders/{order['order_id']}"), (campaign["name"], None)]
    return page(CAMPAIGN_BODY, crumbs=crumbs, page_title=campaign["campaign_id"], c=campaign, o=order, adv=adv, items=items)


@app.get("/inventory")
def inventory_page():
    rows = get_conn().execute(
        """SELECT publisher, deal_id, COUNT(*) AS line_items, COALESCE(SUM(impressions), 0) AS impressions,
                  COALESCE(SUM(budget), 0) AS budget
           FROM dsp_line_items GROUP BY publisher, deal_id
           ORDER BY (deal_id IS NULL), publisher"""
    ).fetchall()
    return page(INVENTORY_BODY, nav="inv", page_title="Inventory", crumbs=[("Inventory", None)], rows=rows)


@app.get("/creatives")
def creatives_page():
    return page(CREATIVES_BODY, nav="cre", page_title="Creatives", crumbs=[("Creatives", None)])


@app.get("/search")
def search_page():
    q = (request.args.get("q") or "").strip()
    if not q:
        return redirect("/")
    like = f"%{q}%"
    conn = get_conn()
    results = {
        "advertisers": conn.execute(
            "SELECT * FROM dsp_advertisers WHERE name LIKE ? OR advertiser_id LIKE ? ORDER BY name LIMIT 50",
            (like, like)).fetchall(),
        "orders": conn.execute(
            """SELECT o.*, a.name AS advertiser FROM dsp_orders o JOIN dsp_advertisers a
               ON a.advertiser_id = o.advertiser_id WHERE o.order_id LIKE ? OR o.name LIKE ?
               ORDER BY o.id DESC LIMIT 50""", (like, like)).fetchall(),
        "campaigns": conn.execute(
            "SELECT * FROM dsp_campaigns WHERE name LIKE ? OR campaign_id LIKE ? ORDER BY id LIMIT 50",
            (like, like)).fetchall(),
        "line_items": conn.execute(
            """SELECT * FROM dsp_line_items WHERE name LIKE ? OR line_item_id LIKE ? OR publisher LIKE ?
               OR deal_id LIKE ? ORDER BY id LIMIT 50""", (like, like, like, like)).fetchall(),
    }
    total = sum(len(v) for v in results.values())
    return page(SEARCH_BODY, page_title="Search", crumbs=[("Search", None)], r=results, total=total)


# ---------------------------------------------------------------- demo data
def load_demo_order():
    """One made-up order so the pages are not empty on first look."""
    conn = get_conn()
    if conn.execute("SELECT 1 FROM dsp_orders WHERE order_id = 'DEMO-1'").fetchone():
        return
    insert_order(conn, {
        "order_id": "DEMO-1", "advertiser": "Demo Brand", "name": "Demo Brand_DEMO-1", "dsp": "Yahoo DSP",
        "flight_start": "2027-01-01", "flight_end": "2027-01-31", "total_budget": 1000.0, "total_impressions": 250000,
        "campaigns": [{
            "name": "Demo Brand_DEMO-1_OpenExchange_Video_Yahoo DSP", "media_type": "Video", "product": "OpenExchange",
            "line_items": [
                {"name": "Demo Brand_DEMO-1_OpenExchange_Video_Yahoo DSP_NoAudience", "variant": "NoAudience",
                 "frequency_cap_per_day": 5, "impressions": 125000, "budget": 500.0},
                {"name": "Demo Brand_DEMO-1_OpenExchange_Video_Yahoo DSP_WithAudience", "variant": "WithAudience",
                 "audience_targeting": "Demo audience", "frequency_cap_per_day": 5, "impressions": 125000, "budget": 500.0},
            ],
        }],
    })


if __name__ == "__main__":
    try:
        get_conn()
        if "--demo" in sys.argv:
            load_demo_order()
    except SchemaOutOfDate as err:
        print(f"ERROR: {err}")
        sys.exit(1)
    print(f"Bidmunk DSP is running at http://localhost:{PORT}")
    print("Leave this window open. Press Ctrl+C to stop it.")
    app.run(host="127.0.0.1", port=PORT, debug=False)
