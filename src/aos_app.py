"""AOS page: a client requests a campaign, which goes into the OMS."""
import json
import os
from urllib.request import urlopen
from flask import Flask, render_template_string, request

import ingest
import oms_db
import push
from validator import DSP_PLATFORMS, MEDIA_TYPES

PORT = int(os.environ.get("AOS_PORT", "5004"))
app = Flask(__name__)

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Buzzbox - {{ "Reporting" if view == "rep" else "Create campaign" }}</title>
<link href="https://fonts.googleapis.com/css2?family=Poppins:wght@400;600;800&display=swap" rel="stylesheet">
<style>
 :root{color-scheme:light dark;--bg:#f6f4ff;--card:#fff;--ink:#1f1a35;--line:#e3defa;--brand:#6d28d9;--soft:#ede7ff}
 @media (prefers-color-scheme:dark){:root{--bg:#120f1f;--card:#1c1830;--ink:#eeeaff;--line:#332c55;--brand:#b79bff;--soft:#2b2350}}
 *{box-sizing:border-box}
 body{margin:0;background:var(--bg);color:var(--ink);font-family:Poppins,"Segoe UI",Arial,sans-serif}
 header{background:linear-gradient(100deg,#4c1d95,#7c3aed 60%,#db2777);color:#fff;padding:16px 28px}
 header b{font-size:34px;font-weight:800;letter-spacing:.5px} header b i{font-style:normal;color:#ffd43b}
 header div{font-size:13px;opacity:.9}
 .shell{display:flex;flex-wrap:wrap;min-height:calc(100vh - 100px)}
 nav{flex:0 0 220px;background:var(--card);border-right:1px solid var(--line);padding:18px 12px}
 nav a{display:block;padding:11px 14px;margin-bottom:6px;border-radius:10px;color:var(--ink);text-decoration:none}
 nav a.on{background:var(--soft);color:var(--brand);font-weight:600}
 main{flex:1 1 320px;max-width:900px;padding:22px 28px;min-width:0}
 h1{font-size:22px;margin:0 0 16px}
 fieldset{background:var(--card);border:1px solid var(--line);border-radius:14px;margin:0 0 16px;padding:16px;
   display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:14px}
 legend{color:var(--brand);font-weight:600;padding:0 6px}
 label{display:grid;gap:5px;font-size:13px}
 input,select{font:inherit;padding:9px;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--ink)}
 button{font:inherit;font-weight:600;padding:12px 28px;border:0;border-radius:10px;background:#6d28d9;color:#fff;cursor:pointer}
 .msg{background:var(--card);border:1px solid var(--brand);border-radius:12px;padding:12px 16px;margin-bottom:16px}
 .table{overflow-x:auto;background:var(--card);border:1px solid var(--line);border-radius:14px}
 table{width:100%;border-collapse:collapse;font-size:13px} th,td{text-align:left;padding:11px 14px;border-bottom:1px solid var(--line)}
</style></head><body>
<header><b>Buzz<i>box</i></b><div>Campaign creation and monitoring</div></header>
<div class="shell"><nav>
 <a href="/" class="{{ 'on' if view != 'rep' }}">Create campaign</a>
 <a href="/reporting" class="{{ 'on' if view == 'rep' }}">Reporting dashboard</a>
</nav><main>
{% if view == "rep" %}
<h1>Reporting dashboard</h1>
{% if dsp_down %}<div class="msg">The DSP isn't reachable, so live status is unavailable.</div>{% endif %}
<div class="table"><table><tr><th>Order</th><th>Advertiser</th><th>Flight</th><th>Impressions</th><th>Budget (USD)</th><th>Status</th></tr>
{% for o in orders %}<tr><td>{{ o.order_id }}</td><td>{{ o.advertiser }}</td><td>{{ o.flight_start }} to {{ o.flight_end }}</td>
<td>{{ "{:,}".format(o.total_impressions) }}</td><td>{{ "{:,.2f}".format(o.total_budget) }}</td>
<td>{{ "Unknown" if dsp_down else ("Set up in DSP" if o.order_id in live else "Awaiting setup") }}</td></tr>
{% else %}<tr><td colspan="6">No campaigns yet.</td></tr>{% endfor %}
</table></div>
{% else %}
<h1>Create campaign</h1>
{% if done %}<div class="msg" role="status">Order {{ done }} received. <a href="/">New request</a></div>{% endif %}
{% if problems %}<div class="msg" role="alert"><b>Not sent:</b>
 <ul>{% for p in problems %}<li>{{ p }}</li>{% endfor %}</ul></div>{% endif %}

{% macro field(name, label, type="text", required=True, extra="") -%}
<label>{{ label }}<input name="{{ name }}" type="{{ type }}" value="{{ f.get(name, '') }}"
 {{ "required" if required }} {{ extra|safe }}></label>
{%- endmacro %}
{% macro pick(name, label, options, required=True) -%}
<label>{{ label }}<select name="{{ name }}" {{ "required" if required }}>
 <option value="">Choose...</option>
 {% for o in options %}<option {{ "selected" if f.get(name) == o }}>{{ o }}</option>{% endfor %}
</select></label>
{%- endmacro %}

<form method="post">
<fieldset><legend>Order</legend>
 {{ field("advertiser", "Advertiser name") }}
 {{ pick("dsp", "DSP platform", dsps) }}
 {{ field("flight_start", "Start date", "date") }}
 {{ field("flight_end", "End date", "date") }}
 {{ field("total_impressions", "Total impressions", "number", extra='min="1" step="1"') }}
 {{ field("cpm", "CPM (USD)", "number", extra='min="0.01" step="0.01"') }}
 {{ field("geo_targeting", "Geo targeting") }}
</fieldset>
{% for n in (1, 2, 3) %}
<fieldset><legend>Media {{ n }}{{ "" if n == 1 else " (optional)" }}</legend>
 {{ pick("type%d" % n, "Media type", types, n == 1) }}
 {{ pick("product%d" % n, "Product", products, n == 1) }}
 {{ field("pct%d" % n, "Share % (blank = equal)", "number", False, 'min="0.01" max="100" step="0.01"') }}
</fieldset>
{% endfor %}
<fieldset><legend>Targeting (blank = product setting)</legend>
 {{ field("frequency_cap_per_day", "Frequency cap per day", "number", False, 'min="1" step="1"') }}
 {{ field("audience_targeting", "Audience", required=False) }}
</fieldset>
<button>Send request</button>
</form>
{% endif %}
</main></div></body></html>"""


def next_order_id(conn):
    ids = [r[0] for r in conn.execute("SELECT order_id FROM orders")]
    return str(max([int(i) for i in ids if str(i).isdecimal()], default=1000) + 1)


@app.get("/reporting")
def reporting():
    orders = oms_db.connect().execute(
        "SELECT * FROM orders WHERE source_file = 'aos' ORDER BY loaded_at DESC").fetchall()
    live, dsp_down = set(), False
    try:
        with urlopen(push.DSP_URL + "/api/orders", timeout=3) as reply:
            live = {str(o["order_id"]) for o in json.load(reply)}
    except (OSError, ValueError):
        dsp_down = True
    return render_template_string(PAGE, view="rep", orders=orders, live=live, dsp_down=dsp_down, f={},
                                  dsps=[], types=[], products=[])


@app.route("/", methods=["GET", "POST"])
def order_form():
    conn = oms_db.connect()
    f, done, problems = request.form, None, []
    if request.method == "POST":
        data = f.to_dict()
        data["order_id"] = next_order_id(conn)
        data["media"] = [
            {"slot": n, "type": f.get(f"type{n}"), "product": f.get(f"product{n}"),
             # the form takes 60, the reader expects "60%"
             "pct": f"{f[f'pct{n}']}%" if f.get(f"pct{n}") else None}
            for n in (1, 2, 3)]
        result = ingest.ingest_orders(conn, [ingest.order_from_json(data, 1)], source_file="aos")
        problems = [p for r in result["rejected"] for p in r["problems"]]
        problems += [r["message"] for r in result["refused"]]
        for saved in result["saved"]:
            done = saved["order_id"]
            if not saved["line_items_ok"]:
                problems.append(saved["line_items_message"])
        if done:
            f = {}
    return render_template_string(
        PAGE, f=f, done=done, problems=problems, dsps=sorted(DSP_PLATFORMS),
        types=sorted(MEDIA_TYPES), products=sorted(oms_db.product_types(conn)))


if __name__ == "__main__":
    oms_db.connect()
    print(f"AOS is running at http://localhost:{PORT}  (Ctrl+C to stop)")
    app.run(host="127.0.0.1", port=PORT, debug=False)
