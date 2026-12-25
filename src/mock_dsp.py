"""Phase 5: a pretend DSP (demand-side platform).

  Page:  http://localhost:5003          campaigns and line items it has received
  API:   POST /api/campaigns            the OMS sends an order's line items here
         GET  /api/campaigns            JSON list of everything the DSP holds
         GET  /api/campaigns/<id>       one campaign

It keeps its OWN database file (data/dsp.db), separate from the OMS,
because a real DSP never shares a database with the OMS.

Settings (kept out of the code, change with environment variables):
  DSP_DB_PATH  default data/dsp.db
  DSP_PORT     default 5003

Usage:
  python src\\mock_dsp.py            start the DSP
  python src\\mock_dsp.py --demo     start it with one made-up demo campaign loaded
"""
import os
import sqlite3
import sys
from datetime import datetime, timezone

from flask import Flask, jsonify, render_template_string, request

DB_PATH = os.environ.get("DSP_DB_PATH", os.path.join("data", "dsp.db"))
PORT = int(os.environ.get("DSP_PORT", "5003"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS dsp_campaigns (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id       TEXT UNIQUE,
    external_order_id TEXT UNIQUE NOT NULL,
    advertiser        TEXT NOT NULL,
    name              TEXT NOT NULL,
    dsp               TEXT,
    flight_start      TEXT NOT NULL,
    flight_end        TEXT NOT NULL,
    total_budget      NUMERIC NOT NULL,
    total_impressions INTEGER NOT NULL,
    status            TEXT NOT NULL,
    created_at        TEXT NOT NULL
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


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def get_conn():
    folder = os.path.dirname(DB_PATH)
    if folder:
        os.makedirs(folder, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    return conn


# ---------------------------------------------------------------- checking
def check_payload(data):
    """Return a list of problems with the incoming campaign (empty = fine)."""
    problems = []
    if not isinstance(data, dict):
        return ["Request body must be a JSON object"]

    for field in ("order_id", "advertiser", "flight_start", "flight_end"):
        if not data.get(field):
            problems.append(f"'{field}' is missing")
    for field in ("total_budget", "total_impressions"):
        value = data.get(field)
        if not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0:
            problems.append(f"'{field}' must be a positive number")

    items = data.get("line_items")
    if not isinstance(items, list) or not items:
        problems.append("'line_items' must be a list with at least one line item")
        return problems

    names = set()
    for position, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            problems.append(f"Line item {position} must be an object")
            continue
        name = item.get("name")
        if not name:
            problems.append(f"Line item {position}: 'name' is missing")
        elif name in names:
            problems.append(f"Line item name '{name}' is used more than once")
        else:
            names.add(name)
        imps = item.get("impressions")
        if not isinstance(imps, int) or isinstance(imps, bool) or imps <= 0:
            problems.append(f"Line item {position}: 'impressions' must be a positive whole number")
        budget = item.get("budget")
        if not isinstance(budget, (int, float)) or isinstance(budget, bool) or budget < 0:
            problems.append(f"Line item {position}: 'budget' must be a number, 0 or more")
    return problems


# ---------------------------------------------------------------- saving
def insert_campaign(conn, data):
    """Save a campaign and its line items, and hand out the DSP's own IDs."""
    with conn:
        cursor = conn.execute(
            """INSERT INTO dsp_campaigns (external_order_id, advertiser, name, dsp, flight_start,
                   flight_end, total_budget, total_impressions, status, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'SCHEDULED', ?)""",
            (str(data["order_id"]), data["advertiser"],
             data.get("name") or f"{data['advertiser']}_{data['order_id']}", data.get("dsp"),
             data["flight_start"], data["flight_end"], data["total_budget"],
             data["total_impressions"], _now()),
        )
        campaign_id = f"CMP-{100000 + cursor.lastrowid}"
        conn.execute("UPDATE dsp_campaigns SET campaign_id = ? WHERE id = ?", (campaign_id, cursor.lastrowid))

        created = []
        for item in data["line_items"]:
            cur = conn.execute(
                """INSERT INTO dsp_line_items (campaign_id, name, media_type, product, variant, publisher,
                       deal_id, audience_targeting, frequency_cap_per_day, impressions, budget,
                       flight_start, flight_end, status)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'SCHEDULED')""",
                (campaign_id, item["name"], item.get("media_type"), item.get("product"), item.get("variant"),
                 item.get("publisher"), item.get("deal_id"), item.get("audience_targeting"),
                 item.get("frequency_cap_per_day"), item["impressions"], item["budget"],
                 item.get("flight_start") or data["flight_start"], item.get("flight_end") or data["flight_end"]),
            )
            line_item_id = f"LI-{500000 + cur.lastrowid}"
            conn.execute("UPDATE dsp_line_items SET line_item_id = ? WHERE id = ?", (line_item_id, cur.lastrowid))
            created.append({"name": item["name"], "line_item_id": line_item_id})
    return campaign_id, created


def load_campaign(conn, campaign_id):
    camp = conn.execute("SELECT * FROM dsp_campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone()
    if camp is None:
        return None
    items = conn.execute("SELECT * FROM dsp_line_items WHERE campaign_id = ? ORDER BY id", (campaign_id,)).fetchall()
    result = dict(camp)
    result["line_items"] = [dict(i) for i in items]
    return result


# ---------------------------------------------------------------- the API
@app.post("/api/campaigns")
def api_create_campaign():
    data = request.get_json(silent=True)
    problems = check_payload(data)
    if problems:
        return jsonify({"error": "The campaign was not accepted", "problems": problems}), 400

    conn = get_conn()
    existing = conn.execute(
        "SELECT campaign_id FROM dsp_campaigns WHERE external_order_id = ?", (str(data["order_id"]),)
    ).fetchone()
    if existing:
        # Same order sent twice: never create a second campaign.
        found = load_campaign(conn, existing["campaign_id"])
        return jsonify({
            "error": f"Order {data['order_id']} already exists in the DSP",
            "campaign_id": found["campaign_id"],
            "line_items": [{"name": i["name"], "line_item_id": i["line_item_id"]} for i in found["line_items"]],
        }), 409

    campaign_id, created = insert_campaign(conn, data)
    return jsonify({"campaign_id": campaign_id, "status": "SCHEDULED", "line_items": created}), 201


@app.get("/api/campaigns")
def api_list_campaigns():
    conn = get_conn()
    ids = [r["campaign_id"] for r in conn.execute("SELECT campaign_id FROM dsp_campaigns ORDER BY id")]
    return jsonify([load_campaign(conn, cid) for cid in ids])


@app.get("/api/campaigns/<campaign_id>")
def api_get_campaign(campaign_id):
    found = load_campaign(get_conn(), campaign_id)
    if found is None:
        return jsonify({"error": f"Campaign {campaign_id} not found"}), 404
    return jsonify(found)


@app.get("/health")
def health():
    return jsonify({"status": "ok"})


# ---------------------------------------------------------------- the page
@app.template_filter("num")
def _num(value):
    return f"{int(value or 0):,}"


@app.template_filter("money")
def _money(value):
    return f"{float(value or 0):,.2f}"


PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Mock DSP</title>
<style>
  :root {
    --bg:#f4f6fb; --card:#ffffff; --ink:#1c2333; --muted:#667085; --line:#e4e7ec;
    --brand:#5b3df5; --brand-soft:#eeeafe; --ok:#067647; --ok-bg:#ecfdf3; --warn:#b54708; --warn-bg:#fffaeb;
  }
  @media (prefers-color-scheme: dark) {
    :root { --bg:#0f1420; --card:#171d2c; --ink:#e8ecf5; --muted:#98a2b3; --line:#2a3246;
            --brand:#8b79ff; --brand-soft:#241f4a; --ok:#47cd89; --ok-bg:#12332a; --warn:#fdb022; --warn-bg:#3a2a0d; }
  }
  * { box-sizing: border-box; }
  body { margin:0; background:var(--bg); color:var(--ink);
         font-family: "Segoe UI", system-ui, -apple-system, Arial, sans-serif; line-height:1.45; }
  header { background:var(--card); border-bottom:1px solid var(--line); padding:18px 28px;
           display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:12px; }
  .brand { display:flex; align-items:center; gap:12px; }
  .logo { width:38px; height:38px; border-radius:10px; background:var(--brand); color:#fff;
          display:grid; place-items:center; font-weight:700; font-size:18px; }
  h1 { font-size:20px; margin:0; }
  .sub { color:var(--muted); font-size:13px; }
  .tools { display:flex; align-items:center; gap:14px; font-size:13px; color:var(--muted); }
  button { background:var(--brand); color:#fff; border:0; border-radius:8px; padding:8px 14px;
           font-size:13px; cursor:pointer; }
  main { max-width:1280px; margin:0 auto; padding:24px 28px 60px; }
  .stats { display:grid; grid-template-columns:repeat(auto-fit,minmax(190px,1fr)); gap:14px; margin-bottom:24px; }
  .stat { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:14px 16px; }
  .stat .label { color:var(--muted); font-size:12px; text-transform:uppercase; letter-spacing:.04em; }
  .stat .value { font-size:24px; font-weight:650; margin-top:4px; }
  .campaign { background:var(--card); border:1px solid var(--line); border-radius:14px; margin-bottom:22px; overflow:hidden; }
  .c-head { padding:16px 20px; border-bottom:1px solid var(--line); }
  .c-title { display:flex; align-items:center; gap:10px; flex-wrap:wrap; }
  .c-title h2 { font-size:17px; margin:0; }
  .badge { font-size:11px; font-weight:600; padding:3px 9px; border-radius:99px; background:var(--brand-soft); color:var(--brand); }
  .badge.status { background:var(--warn-bg); color:var(--warn); }
  .badge.active { background:var(--ok-bg); color:var(--ok); }
  .c-meta { display:flex; flex-wrap:wrap; gap:6px 26px; margin-top:8px; color:var(--muted); font-size:13px; }
  .c-meta b { color:var(--ink); font-weight:600; }
  .table-wrap { overflow-x:auto; }
  table { border-collapse:collapse; width:100%; font-size:13px; }
  th { text-align:left; color:var(--muted); font-weight:600; font-size:11px; text-transform:uppercase;
       letter-spacing:.04em; padding:10px 14px; border-bottom:1px solid var(--line); white-space:nowrap; }
  td { padding:10px 14px; border-bottom:1px solid var(--line); vertical-align:top; }
  tr:last-child td { border-bottom:0; }
  td.num, th.num { text-align:right; white-space:nowrap; }
  .id { font-family: Consolas, "Courier New", monospace; font-size:12px; white-space:nowrap; }
  .name { min-width:340px; word-break:break-word; }
  .muted { color:var(--muted); }
  .empty { background:var(--card); border:1px dashed var(--line); border-radius:14px; padding:46px 24px;
           text-align:center; color:var(--muted); }
  .empty h2 { color:var(--ink); font-size:18px; margin:0 0 6px; }
</style>
</head>
<body>
<header>
  <div class="brand">
    <div class="logo">D</div>
    <div>
      <h1>Mock DSP</h1>
      <div class="sub">Demand-side platform &middot; practice replica</div>
    </div>
  </div>
  <div class="tools">
    <label><input type="checkbox" id="auto" checked> Auto-refresh (10s)</label>
    <button onclick="location.reload()">Refresh</button>
  </div>
</header>
<main>
  <section class="stats">
    <div class="stat"><div class="label">Campaigns</div><div class="value">{{ stats.campaigns }}</div></div>
    <div class="stat"><div class="label">Line items</div><div class="value">{{ stats.line_items }}</div></div>
    <div class="stat"><div class="label">Total budget (USD)</div><div class="value">{{ stats.budget|money }}</div></div>
    <div class="stat"><div class="label">Total impressions</div><div class="value">{{ stats.impressions|num }}</div></div>
  </section>

  {% if not campaigns %}
  <div class="empty">
    <h2>No campaigns yet</h2>
    <div>Campaigns pushed from the OMS will appear here with the IDs this DSP assigns.</div>
  </div>
  {% endif %}

  {% for c in campaigns %}
  <article class="campaign">
    <div class="c-head">
      <div class="c-title">
        <h2>{{ c.name }}</h2>
        <span class="badge">{{ c.campaign_id }}</span>
        <span class="badge status {{ 'active' if c.status == 'ACTIVE' else '' }}">{{ c.status }}</span>
      </div>
      <div class="c-meta">
        <span>Advertiser <b>{{ c.advertiser }}</b></span>
        <span>OMS order <b>{{ c.external_order_id }}</b></span>
        <span>Flight <b>{{ c.flight_start }} to {{ c.flight_end }}</b></span>
        <span>Budget <b>{{ c.total_budget|money }} USD</b></span>
        <span>Impressions <b>{{ c.total_impressions|num }}</b></span>
        <span>Received <b>{{ c.created_at }}</b></span>
      </div>
    </div>
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Line item ID</th><th>Name</th><th>Inventory</th><th>Audience</th>
            <th class="num">Freq cap/day</th><th class="num">Impressions</th><th class="num">Budget (USD)</th>
            <th class="num">Delivered</th><th class="num">Spend</th><th>Status</th>
          </tr>
        </thead>
        <tbody>
          {% for li in c.line_items %}
          <tr>
            <td class="id">{{ li.line_item_id }}</td>
            <td class="name">{{ li.name }}</td>
            <td>{% if li.deal_id %}{{ li.publisher }}<div class="id muted">{{ li.deal_id }}</div>{% else %}<span class="muted">Open exchange</span>{% endif %}</td>
            <td>{% if li.audience_targeting %}{{ li.audience_targeting }}{% else %}<span class="muted">None</span>{% endif %}</td>
            <td class="num">{{ li.frequency_cap_per_day }}</td>
            <td class="num">{{ li.impressions|num }}</td>
            <td class="num">{{ li.budget|money }}</td>
            <td class="num">{{ li.delivered_impressions|num }}</td>
            <td class="num">{{ li.spend|money }}</td>
            <td><span class="badge status">{{ li.status }}</span></td>
          </tr>
          {% endfor %}
        </tbody>
      </table>
    </div>
  </article>
  {% endfor %}
</main>
<script>
  setInterval(function () {
    if (document.getElementById("auto").checked) { location.reload(); }
  }, 10000);
</script>
</body>
</html>
"""


@app.get("/")
def home():
    conn = get_conn()
    ids = [r["campaign_id"] for r in conn.execute("SELECT campaign_id FROM dsp_campaigns ORDER BY id DESC")]
    campaigns = [load_campaign(conn, cid) for cid in ids]
    stats = {
        "campaigns": len(campaigns),
        "line_items": sum(len(c["line_items"]) for c in campaigns),
        "budget": sum(float(c["total_budget"]) for c in campaigns),
        "impressions": sum(int(c["total_impressions"]) for c in campaigns),
    }
    return render_template_string(PAGE, campaigns=campaigns, stats=stats)


# ---------------------------------------------------------------- demo data
def load_demo_campaign():
    """One made-up campaign so the page is not empty on first look."""
    conn = get_conn()
    exists = conn.execute("SELECT 1 FROM dsp_campaigns WHERE external_order_id = 'DEMO-1'").fetchone()
    if exists:
        return
    insert_campaign(conn, {
        "order_id": "DEMO-1", "advertiser": "Demo Brand", "name": "Demo Brand_DEMO-1",
        "dsp": "Yahoo DSP", "flight_start": "2027-01-01", "flight_end": "2027-01-31",
        "total_budget": 1000.0, "total_impressions": 250000,
        "line_items": [
            {"name": "Demo Brand_DEMO-1_OpenExchange_Video_Yahoo DSP_NoAudience", "media_type": "Video",
             "product": "OpenExchange", "variant": "NoAudience", "frequency_cap_per_day": 5,
             "impressions": 125000, "budget": 500.0},
            {"name": "Demo Brand_DEMO-1_OpenExchange_Video_Yahoo DSP_WithAudience", "media_type": "Video",
             "product": "OpenExchange", "variant": "WithAudience", "audience_targeting": "Demo audience",
             "frequency_cap_per_day": 5, "impressions": 125000, "budget": 500.0},
        ],
    })


if __name__ == "__main__":
    if "--demo" in sys.argv:
        load_demo_campaign()
    print(f"Mock DSP is running at http://localhost:{PORT}")
    print("Leave this window open. Press Ctrl+C to stop it.")
    app.run(host="127.0.0.1", port=PORT, debug=False)
