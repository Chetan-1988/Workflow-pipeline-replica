"""The OMS (order management system), practice replica.

Pages (http://localhost:5002)
  /                        Advertisers
  /advertiser?name=...     the orders of one advertiser
  /orders                  all orders (push buttons, "Push all ready orders")
  /orders/<id>             one order: details, campaigns, audit log, push
  /campaigns/<id>          the line items inside one campaign
  /products                the products and their rules (add, edit, delete)
  /search?q=...            search everything (names and IDs)
API
  POST /api/orders         send orders in as JSON (the AOS page will use this)
  GET  /api/orders/<id>    one order as JSON

Settings (kept out of the code, change with environment variables):
  OMS_PORT (default 5002), OMS_DB_PATH (default data/oms.db), DSP_URL (default http://localhost:5003)

Usage:
  python src\\oms_app.py
"""
import os
import sys
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from flask import Flask, jsonify, redirect, render_template_string, request, url_for

import ingest
import oms_db
import push

PORT = int(os.environ.get("OMS_PORT", "5002"))

app = Flask(__name__)

STATUS_LABEL = {
    "RECEIVED": "Received",
    "LINE_ITEMS_CREATED": "Ready to push",
    "PUSHING": "Pushing",
    "PUSHED_TO_DSP": "Pushed to DSP",
    "PUSH_FAILED": "Push failed",
    "READY": "Ready",
    "PUSHED": "Pushed",
}
STATUS_CLASS = {
    "RECEIVED": "neutral",
    "LINE_ITEMS_CREATED": "ready",
    "PUSHING": "ready",
    "PUSHED_TO_DSP": "ok",
    "PUSH_FAILED": "bad",
    "READY": "ready",
    "PUSHED": "ok",
}


@app.template_filter("num")
def _num(value):
    return f"{int(value or 0):,}"


@app.template_filter("money")
def _money(value):
    return f"{float(value or 0):,.2f}"


@app.template_filter("label")
def _label(status):
    return STATUS_LABEL.get(status, status)


@app.template_filter("scls")
def _scls(status):
    return STATUS_CLASS.get(status, "neutral")


LAYOUT_TOP = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{ page_title }} - OMS</title>
<style>
  :root {
    --bg:#F2F5FC; --card:#ffffff; --ink:#1c2333; --muted:#667085; --line:#dfe4f0;
    --brand:#1E3A8A; --brand-soft:#DBE7FF; --head:#1E40AF; --n:#1E40AF;
    --ok:#067647; --ok-bg:#ecfdf3; --warn:#b54708; --warn-bg:#fffaeb; --bad:#b42318; --bad-bg:#fef3f2;
  }
  @media (prefers-color-scheme: dark) {
    :root { --bg:#0e1322; --card:#161d31; --ink:#e8ecf7; --muted:#98a2b8; --line:#273049;
            --brand:#9DB7FF; --brand-soft:#1c2b57; --head:#1B2F7A; --n:#9DB7FF;
            --ok:#47cd89; --ok-bg:#12332a; --warn:#fdb022; --warn-bg:#3a2a0d; --bad:#f97066; --bad-bg:#3b1512; }
  }
  * { box-sizing: border-box; }
  body { margin:0; background:var(--bg); color:var(--ink);
         font-family: "Segoe UI", system-ui, -apple-system, Arial, sans-serif; line-height:1.45; }
  a { color:var(--brand); }
  .top { background:var(--head); color:#fff; display:flex; align-items:center; gap:22px; padding:12px 24px;
         position:sticky; top:0; z-index:5; }
  .brand { display:flex; align-items:center; gap:12px; text-decoration:none; color:#fff; min-width:250px; }
  .logo { width:44px; height:44px; border-radius:11px; background:#fff; color:var(--head);
          display:grid; place-items:center; font-weight:800; font-size:15px; letter-spacing:.02em; }
  .brand h1 { font-size:20px; margin:0; color:#fff; line-height:1.1; }
  .brand .sub { color:#C7D6FF; font-size:12px; }
  .search { flex:1; max-width:640px; }
  .search input { width:100%; padding:10px 14px; border-radius:10px; border:0; font-size:14px;
                  background:rgba(255,255,255,.96); color:#1c2333; }
  .top a.dsp { color:#fff; font-size:13px; white-space:nowrap; }
  .shell { display:grid; grid-template-columns:220px minmax(0,1fr); min-height:calc(100vh - 70px); }
  .side { background:var(--card); border-right:1px solid var(--line); padding:16px 12px; }
  .side a { display:flex; align-items:center; gap:10px; padding:10px 12px; border-radius:10px; color:var(--ink);
            text-decoration:none; font-size:14px; margin-bottom:4px; }
  .side a:hover { background:var(--brand-soft); }
  .side a.on { background:var(--brand-soft); color:var(--brand); font-weight:600; }
  .side .hint { color:var(--muted); font-size:12px; padding:14px 12px 0; }
  .content { padding:20px 28px 60px; min-width:0; }
  .crumbs { font-size:13px; color:var(--muted); margin-bottom:12px; }
  .crumbs a { text-decoration:none; }
  .crumbs .sep { margin:0 6px; }
  h2 { font-size:20px; margin:0 0 4px; }
  .lead { color:var(--muted); font-size:13px; margin:0 0 16px; }
  .notice { border-radius:10px; padding:12px 16px; margin-bottom:18px; font-size:14px; border:1px solid var(--line); }
  .notice.ok { background:var(--ok-bg); color:var(--ok); }
  .notice.err { background:var(--bad-bg); color:var(--bad); }
  .stats { display:grid; grid-template-columns:repeat(auto-fit,minmax(170px,1fr)); gap:12px; margin-bottom:20px; }
  .stat { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:12px 16px; }
  .stat .label { color:var(--muted); font-size:12px; text-transform:uppercase; letter-spacing:.04em; }
  .stat .value { font-size:22px; font-weight:650; margin-top:2px; color:var(--n); }
  .bar { display:flex; justify-content:space-between; align-items:center; gap:12px; flex-wrap:wrap; margin-bottom:14px; }
  .bar h2 { margin:0; }
  .card { background:var(--card); border:1px solid var(--line); border-radius:14px; margin-bottom:20px; overflow:hidden; }
  .card h3 { font-size:15px; margin:0; padding:14px 18px; border-bottom:1px solid var(--line); }
  .card .pad { padding:14px 18px; font-size:13px; color:var(--muted); }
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
  .badge { font-size:11px; font-weight:600; padding:3px 9px; border-radius:99px; white-space:nowrap;
           background:var(--brand-soft); color:var(--brand); display:inline-block; }
  .badge.neutral { background:var(--line); color:var(--muted); }
  .badge.ready { background:var(--warn-bg); color:var(--warn); }
  .badge.ok { background:var(--ok-bg); color:var(--ok); }
  .badge.bad { background:var(--bad-bg); color:var(--bad); }
  button.push { background:var(--head); color:#fff; border:0; border-radius:8px; padding:8px 14px;
                font-size:13px; font-weight:600; cursor:pointer; }
  button.push:disabled { opacity:.6; cursor:default; }
  button.light { background:#fff; color:var(--head); border:0; border-radius:8px; padding:8px 14px;
                 font-size:13px; font-weight:600; cursor:pointer; }
  .grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(220px,1fr)); gap:12px 26px; padding:16px 18px; }
  .grid .k { color:var(--muted); font-size:12px; }
  .grid .v { font-weight:600; font-size:14px; }
  .empty { background:var(--card); border:1px dashed var(--line); border-radius:14px; padding:46px 24px;
           text-align:center; color:var(--muted); }
  .empty h2 { color:var(--ink); font-size:18px; margin:0 0 6px; }
  @media (max-width: 860px) {
    .shell { grid-template-columns:1fr; }
    .side { display:flex; gap:6px; overflow-x:auto; border-right:0; border-bottom:1px solid var(--line); }
    .side .hint { display:none; }
    .brand { min-width:0; } .brand .sub { display:none; }
  }
</style>
</head>
<body>
{% macro icon(name) -%}
<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
{% if name == 'adv' %}<circle cx="12" cy="8" r="4"/><path d="M4 21c0-4.4 3.6-8 8-8s8 3.6 8 8"/>
{% elif name == 'ord' %}<path d="M6 3h9l4 4v14H6z"/><path d="M14 3v5h5"/><path d="M9 13h7M9 17h7"/>
{% elif name == 'prod' %}<path d="M12 3l9 5v8l-9 5-9-5V8z"/><path d="M3 8l9 5 9-5M12 13v8"/>
{% endif %}</svg>
{%- endmacro %}
{% macro push_button(order_id, status, back) -%}
{% if status in ('LINE_ITEMS_CREATED', 'PUSH_FAILED') %}
<form method="post" action="/orders/{{ order_id|urlencode }}/push" style="margin:0"
      onsubmit="if(!confirm('Push this order to the DSP?')){return false;}this.querySelector('button').disabled=true;">
  <input type="hidden" name="back" value="{{ back }}">
  <button class="push" type="submit">Push to DSP</button>
</form>
{% endif %}
{%- endmacro %}
<header class="top">
  <a class="brand" href="/">
    <div class="logo">OMS</div>
    <div><h1>Order Management System</h1><div class="sub">Review orders and push them to the DSP</div></div>
  </a>
  <form class="search" action="/search" method="get">
    <input type="search" name="q" value="{{ q }}" placeholder="Search advertisers, orders, campaigns, line items or IDs" aria-label="Search">
  </form>
  <a class="dsp" href="{{ dsp_url }}" target="_blank" rel="noopener">Open DSP &nearr;</a>
</header>
<div class="shell">
  <nav class="side">
    <a class="{{ 'on' if nav == 'adv' else '' }}" href="/">{{ icon('adv') }} Advertisers</a>
    <a class="{{ 'on' if nav == 'ord' else '' }}" href="/orders">{{ icon('ord') }} Orders</a>
    <a class="{{ 'on' if nav == 'prod' else '' }}" href="/products">{{ icon('prod') }} Products</a>
    <div class="hint">Advertisers &rsaquo; Orders &rsaquo; Campaigns &rsaquo; Line items</div>
  </nav>
  <main class="content">
  {% if crumbs %}
  <div class="crumbs">
    {% for label, url in crumbs %}{% if url %}<a href="{{ url }}">{{ label }}</a>{% else %}{{ label }}{% endif %}{% if not loop.last %}<span class="sep">&rsaquo;</span>{% endif %}{% endfor %}
  </div>
  {% endif %}
  {% if notice %}<div class="notice {{ kind }}">{{ notice }}</div>{% endif %}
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
  <div class="stat"><div class="label">Ready to push</div><div class="value">{{ stats.ready }}</div></div>
  <div class="stat"><div class="label">Pushed to DSP</div><div class="value">{{ stats.pushed }}</div></div>
  <div class="stat"><div class="label">Total budget (USD)</div><div class="value">{{ stats.budget|money }}</div></div>
</section>
{% if not advertisers %}
<div class="empty"><h2>No advertisers yet</h2><div>Orders sent from the AOS page, or loaded from an Excel file, will appear here.</div></div>
{% else %}
<div class="card"><div class="table-wrap"><table>
  <thead><tr><th>Advertiser</th><th class="num">Orders</th><th class="num">Campaigns</th><th class="num">Ready to push</th>
    <th class="num">Pushed</th><th class="num">Budget (USD)</th></tr></thead>
  <tbody>
  {% for a in advertisers %}
  <tr>
    <td><a href="/advertiser?name={{ a.advertiser|urlencode }}"><b>{{ a.advertiser }}</b></a></td>
    <td class="num">{{ a.orders }}</td><td class="num">{{ a.campaigns }}</td>
    <td class="num">{{ a.ready }}</td><td class="num">{{ a.pushed }}</td><td class="num">{{ a.budget|money }}</td>
  </tr>
  {% endfor %}
  </tbody></table></div></div>
{% endif %}
"""

ORDERS_TABLE = """
<div class="card"><div class="table-wrap"><table>
  <thead><tr><th>Order ID</th>{% if show_advertiser %}<th>Advertiser</th>{% endif %}<th>DSP</th><th>Flight</th>
    <th class="num">Budget (USD)</th><th class="num">Campaigns</th><th class="num">Line items</th>
    <th>Status</th><th></th></tr></thead>
  <tbody>
  {% for o in orders %}
  <tr>
    <td class="id"><a href="/orders/{{ o.order_id|urlencode }}">{{ o.order_id }}</a></td>
    {% if show_advertiser %}<td><a href="/advertiser?name={{ o.advertiser|urlencode }}">{{ o.advertiser }}</a></td>{% endif %}
    <td>{{ o.dsp }}</td>
    <td style="white-space:nowrap">{{ o.flight_start }} to {{ o.flight_end }}</td>
    <td class="num">{{ o.total_budget|money }}</td>
    <td class="num">{{ o.campaign_count }}</td><td class="num">{{ o.li_count }}</td>
    <td><span class="badge {{ o.status|scls }}">{{ o.status|label }}</span></td>
    <td>{{ push_button(o.order_id, o.status, back) }}</td>
  </tr>
  {% endfor %}
  </tbody></table></div></div>
"""

ADVERTISER_BODY = """
<div class="bar"><div><h2>{{ name }}</h2><p class="lead" style="margin:4px 0 0">Orders for this advertiser.</p></div></div>
""" + ORDERS_TABLE

ORDERS_BODY = """
<div class="bar">
  <div><h2>Orders</h2><p class="lead" style="margin:4px 0 0">Every order in the OMS, newest first.</p></div>
  {% if ready %}
  <form method="post" action="/push-all" style="margin:0"
        onsubmit="if(!confirm('Push all ready orders to the DSP?')){return false;}this.querySelector('button').disabled=true;">
    <button class="push" type="submit">Push all ready orders ({{ ready }})</button>
  </form>
  {% endif %}
</div>
{% if not orders %}
<div class="empty"><h2>No orders yet</h2><div>Orders sent from the AOS page, or loaded from an Excel file, will appear here.</div></div>
{% else %}
""" + ORDERS_TABLE + """
{% endif %}
"""

ORDER_BODY = """
<div class="bar">
  <div><h2>Order {{ o.order_id }} <span class="badge {{ o.status|scls }}">{{ o.status|label }}</span></h2>
    <p class="lead" style="margin:4px 0 0">{{ o.advertiser }}</p></div>
  <div>
    {{ push_button(o.order_id, o.status, back) }}
    {% if pushed %}<a href="{{ dsp_url }}/orders/{{ o.order_id|urlencode }}" target="_blank" rel="noopener">Open this order in the DSP &nearr;</a>{% endif %}
  </div>
</div>
{% if pushed %}
<div class="notice ok">Pushed to the DSP on {{ pushed.pushed_at }}. DSP advertiser ID: <b>{{ pushed.dsp_advertiser_id }}</b></div>
{% endif %}

<div class="card"><h3>Order details</h3><div class="grid">
  <div><div class="k">Advertiser</div><div class="v"><a href="/advertiser?name={{ o.advertiser|urlencode }}">{{ o.advertiser }}</a></div></div>
  <div><div class="k">DSP</div><div class="v">{{ o.dsp }}</div></div>
  <div><div class="k">Flight</div><div class="v">{{ o.flight_start }} to {{ o.flight_end }} ({{ o.flight_days }} days)</div></div>
  <div><div class="k">Total impressions</div><div class="v">{{ o.total_impressions|num }}</div></div>
  <div><div class="k">CPM (USD)</div><div class="v">{{ o.cpm|money }}</div></div>
  <div><div class="k">Total budget (USD)</div><div class="v">{{ o.total_budget|money }}</div></div>
  <div><div class="k">Frequency cap per day</div><div class="v">{{ o.frequency_cap_per_day or "From the product" }}</div></div>
  <div><div class="k">Audience targeting</div><div class="v">{{ o.audience_targeting or "From the product" }}</div></div>
  <div><div class="k">Geo targeting</div><div class="v">{{ o.geo_targeting }}</div></div>
  <div><div class="k">Source</div><div class="v">{{ o.source_file or '-' }}</div></div>
  <div><div class="k">Loaded</div><div class="v">{{ o.loaded_at }}</div></div>
</div></div>

<div class="card"><h3>Campaigns ({{ campaigns|length }})</h3><div class="table-wrap"><table>
  <thead><tr><th>Campaign</th><th>Media</th><th>Product</th><th class="num">Share</th><th class="num">Line items</th>
    <th class="num">Impressions</th><th class="num">Budget (USD)</th><th>DSP campaign ID</th><th>Status</th></tr></thead>
  <tbody>
  {% for c in campaigns %}
  <tr>
    <td class="name"><a href="/campaigns/{{ c.campaign_pk }}">{{ c.name }}</a></td>
    <td>{{ c.media_type }}</td><td>{{ c.product }}</td>
    <td class="num">{{ '%.2f'|format(c.share_pct * 100) }}%</td><td class="num">{{ c.li_count }}</td>
    <td class="num">{{ c.impressions|num }}</td><td class="num">{{ c.budget|money }}</td>
    <td class="id">{% if c.dsp_campaign_id %}{{ c.dsp_campaign_id }}{% else %}<span class="muted">-</span>{% endif %}</td>
    <td><span class="badge {{ c.status|scls }}">{{ c.status|label }}</span></td>
  </tr>
  {% endfor %}
  </tbody></table></div></div>

<div class="card"><h3>Audit log</h3><div class="table-wrap"><table>
  <thead><tr><th>When</th><th>Event</th><th>Details</th></tr></thead>
  <tbody>
  {% for e in log %}
  <tr><td style="white-space:nowrap">{{ e.logged_at }}</td><td class="id">{{ e.event }}</td><td>{{ e.detail }}</td></tr>
  {% endfor %}
  </tbody></table></div></div>
"""

CAMPAIGN_BODY = """
<div class="bar">
  <div><h2>{{ c.name }}</h2><p class="lead" style="margin:4px 0 0">{{ c.media_type }} &middot; {{ c.product }}</p></div>
  <span class="badge {{ c.status|scls }}">{{ c.status|label }}</span>
</div>
<div class="card"><div class="grid">
  <div><div class="k">Order</div><div class="v"><a href="/orders/{{ o.order_id|urlencode }}">{{ o.order_id }}</a></div></div>
  <div><div class="k">Advertiser</div><div class="v"><a href="/advertiser?name={{ o.advertiser|urlencode }}">{{ o.advertiser }}</a></div></div>
  <div><div class="k">Share of order</div><div class="v">{{ '%.2f'|format(c.share_pct * 100) }}%</div></div>
  <div><div class="k">Impressions</div><div class="v">{{ c.impressions|num }}</div></div>
  <div><div class="k">Budget (USD)</div><div class="v">{{ c.budget|money }}</div></div>
  <div><div class="k">DSP campaign ID</div><div class="v">{{ c.dsp_campaign_id or '-' }}</div></div>
</div></div>
<div class="card"><h3>Line items ({{ items|length }})</h3><div class="table-wrap"><table>
  <thead><tr><th>Name</th><th>Inventory</th><th>Audience</th><th class="num">Freq cap/day</th>
    <th class="num">Impressions</th><th class="num">Budget (USD)</th><th>DSP line item ID</th><th>Status</th></tr></thead>
  <tbody>
  {% for li in items %}
  <tr>
    <td class="name">{{ li.name }}</td>
    <td>{% if li.deal_id %}{{ li.publisher }}<div class="id muted">{{ li.deal_id }}</div>{% else %}<span class="muted">Open exchange</span>{% endif %}</td>
    <td>{% if li.audience_targeting %}{{ li.audience_targeting }}{% else %}<span class="muted">None</span>{% endif %}</td>
    <td class="num">{{ li.frequency_cap_per_day }}</td>
    <td class="num">{{ li.impressions|num }}</td><td class="num">{{ li.budget|money }}</td>
    <td class="id">{% if li.dsp_line_item_id %}{{ li.dsp_line_item_id }}{% else %}<span class="muted">-</span>{% endif %}</td>
    <td><span class="badge {{ li.status|scls }}">{{ li.status|label }}</span></td>
  </tr>
  {% endfor %}
  </tbody></table></div></div>
"""

PRODUCTS_BODY = """
<h2>Products</h2>
<p class="lead">Click a product name to change its settings.</p>
<div class="card"><div class="table-wrap"><table>
  <thead><tr><th>Product</th><th>Line items</th><th>Frequency cap per day</th><th></th></tr></thead>
  <tbody>
  {% for name, (kind, about) in products.items() %}
  <tr><td><a href="/products/{{ name }}"><b>{{ name }}</b></a></td><td>{{ about }}</td>
      <td>{{ caps.get(name) or "None set" }}</td>
      <td><form method="post" action="/products/{{ name }}/delete" onsubmit="return confirm('Delete {{ name }}?')"><button type="submit">Delete</button></form></td></tr>
  {% endfor %}
  </tbody></table></div></div>
<div class="card"><h3>Add product</h3><div class="pad">
  <form method="post" action="/products">
    <input name="name" placeholder="Product name" maxlength="40" required>
    <select name="type">{% for t in types %}<option value="{{ t }}">Behaves like {{ t }}</option>{% endfor %}</select>
    <button class="push" type="submit">Add product</button>
  </form></div></div>
"""

PRODUCT_BODY = """
<h2>{{ product }}</h2>
<p class="lead">{{ about }}. Changes are for new orders only.</p>
<form method="post" action="/products/{{ product }}">
<div class="card"><h3>Frequency cap</h3>
  <div class="pad">Impressions per person per day, applied to each line item.
    Used only when the order has no cap.<br><br>
    <input name="frequency_cap" type="number" min="1" step="1" value="{{ cap or '' }}" placeholder="e.g. 5"></div></div>
<div class="card"><h3>Audience targeting</h3>
  <div class="pad">{% if ptype == "Standard" %}Applied to every publisher line item. Used only when the order has no audience.
    {% else %}Applied to the _WithAudience line item only. Used only when the order has no audience.{% endif %}<br><br>
    <input name="audience" size="50" maxlength="200" value="{{ audience or '' }}" placeholder="e.g. Adults 25-54, sports fans"></div></div>
{% if ptype == "Standard" %}
<div class="card"><h3>Publishers</h3>
  <div class="pad">Leave every Share % empty for an equal split, or fill all active ones so they total 100.
    Leave CPM empty to use the order CPM.</div>
  <div class="table-wrap"><table>
    <thead><tr><th>Publisher</th><th>Deal ID</th><th>Share %</th><th>CPM (USD)</th><th>Active</th></tr></thead>
    <tbody>
    {% for p in publishers %}
    <tr><td><b>{{ p.name }}</b><input type="hidden" name="name" value="{{ p.name }}"></td>
        <td><input name="deal_id" value="{{ p.deal_id }}" required></td>
        <td><input name="pct" type="number" min="0.01" max="100" step="0.01" value="{{ p.pct if p.pct is not none else '' }}"></td>
        <td><input name="cpm" type="number" min="0.01" step="0.01" value="{{ p.cpm if p.cpm is not none else '' }}"></td>
        <td><input type="checkbox" name="active" value="{{ p.name }}" {% if p.active %}checked{% endif %}></td></tr>
    {% endfor %}
    <tr><td><input name="new_name" placeholder="New publisher"></td>
        <td><input name="new_deal_id" placeholder="Deal ID"></td>
        <td><input name="new_pct" type="number" min="0.01" max="100" step="0.01"></td>
        <td><input name="new_cpm" type="number" min="0.01" step="0.01"></td>
        <td><input type="checkbox" name="new_active" checked></td></tr>
    </tbody></table></div>
</div>
{% else %}
<div class="card"><h3>Line items</h3><div class="table-wrap"><table>
  <thead><tr><th>Line item</th><th class="num">Share of the campaign</th><th>Audience targeting</th><th>Frequency cap</th></tr></thead>
  <tbody>
    <tr><td>_NoAudience</td><td class="num">50%</td><td>None</td><td>Same on both line items</td></tr>
    <tr><td>_WithAudience</td><td class="num">50%</td><td>The order's audience</td><td>Same on both line items</td></tr>
  </tbody></table></div></div>

{% endif %}
<button class="push" type="submit">Save changes</button>
</form>
"""

SEARCH_BODY = """
<h2>Search results</h2>
<p class="lead">{% if total %}{{ total }} result(s) for &ldquo;{{ q }}&rdquo;{% else %}Nothing found for &ldquo;{{ q }}&rdquo;. Try part of a name or an ID such as 1001.{% endif %}</p>

{% if r.advertisers %}<div class="card"><h3>Advertisers ({{ r.advertisers|length }})</h3><div class="table-wrap"><table><tbody>
  {% for a in r.advertisers %}<tr><td><a href="/advertiser?name={{ a.advertiser|urlencode }}"><b>{{ a.advertiser }}</b></a></td></tr>{% endfor %}
</tbody></table></div></div>{% endif %}

{% if r.orders %}<div class="card"><h3>Orders ({{ r.orders|length }})</h3><div class="table-wrap"><table><tbody>
  {% for o in r.orders %}<tr><td class="id"><a href="/orders/{{ o.order_id|urlencode }}">{{ o.order_id }}</a></td><td>{{ o.advertiser }}</td><td><span class="badge {{ o.status|scls }}">{{ o.status|label }}</span></td></tr>{% endfor %}
</tbody></table></div></div>{% endif %}

{% if r.campaigns %}<div class="card"><h3>Campaigns ({{ r.campaigns|length }})</h3><div class="table-wrap"><table><tbody>
  {% for c in r.campaigns %}<tr><td class="name"><a href="/campaigns/{{ c.campaign_pk }}">{{ c.name }}</a></td><td class="id">{{ c.dsp_campaign_id or '' }}</td><td class="muted">Order {{ c.order_id }}</td></tr>{% endfor %}
</tbody></table></div></div>{% endif %}

{% if r.line_items %}<div class="card"><h3>Line items ({{ r.line_items|length }})</h3><div class="table-wrap"><table><tbody>
  {% for l in r.line_items %}<tr><td class="name"><a href="/campaigns/{{ l.campaign_pk }}">{{ l.name }}</a></td><td class="id">{{ l.dsp_line_item_id or '' }}</td><td class="muted">{{ l.publisher or '' }} {{ l.deal_id or '' }}</td></tr>{% endfor %}
</tbody></table></div></div>{% endif %}
"""

NOT_FOUND_BODY = """
<div class="empty"><h2>{{ what }} not found</h2><a href="/">Back to advertisers</a></div>
"""


def _back_url():
    """The page we are on, so a push button can return here."""
    query = {k: v for k, v in request.args.items() if k not in ("notice", "kind")}
    return request.path + (("?" + urlencode(query)) if query else "")


def page(body, nav="adv", crumbs=None, page_title="Advertisers", status=200, **context):
    html = render_template_string(
        LAYOUT_TOP + body + LAYOUT_BOTTOM,
        nav=nav, crumbs=crumbs or [], page_title=page_title, q=request.args.get("q", ""),
        notice=request.args.get("notice"), kind="err" if request.args.get("kind") == "err" else "ok",
        dsp_url=push.DSP_URL, back=_back_url(), **context,
    )
    return html, status


def _redirect_back(default, notice, kind):
    back = request.form.get("back") or default
    if not back.startswith("/") or back.startswith("//"):
        back = default
    parts = urlsplit(back)
    query = dict(parse_qsl(parts.query))
    query["notice"], query["kind"] = notice, kind
    return redirect(urlunsplit(("", "", parts.path, urlencode(query), "")))


ORDER_SELECT = """SELECT o.*,
    (SELECT COUNT(*) FROM campaigns c WHERE c.order_id = o.order_id) AS campaign_count,
    (SELECT COUNT(*) FROM line_items l WHERE l.order_id = o.order_id) AS li_count
    FROM orders o"""


@app.get("/")
def home():
    conn = oms_db.connect()
    advertisers = conn.execute(
        """SELECT o.advertiser,
             COUNT(*) AS orders,
             (SELECT COUNT(*) FROM campaigns c JOIN orders o2 ON o2.order_id = c.order_id
                WHERE o2.advertiser = o.advertiser) AS campaigns,
             SUM(CASE WHEN o.status IN ('LINE_ITEMS_CREATED', 'PUSH_FAILED') THEN 1 ELSE 0 END) AS ready,
             SUM(CASE WHEN o.status = 'PUSHED_TO_DSP' THEN 1 ELSE 0 END) AS pushed,
             SUM(o.total_budget) AS budget
           FROM orders o GROUP BY o.advertiser ORDER BY o.advertiser"""
    ).fetchall()
    stats = {
        "advertisers": len(advertisers),
        "orders": sum(a["orders"] for a in advertisers),
        "ready": sum(a["ready"] for a in advertisers),
        "pushed": sum(a["pushed"] for a in advertisers),
        "budget": sum(float(a["budget"]) for a in advertisers),
    }
    return page(HOME_BODY, nav="adv", page_title="Advertisers", advertisers=advertisers, stats=stats)


@app.get("/advertiser")
def advertiser_page():
    name = request.args.get("name", "")
    conn = oms_db.connect()
    orders = conn.execute(ORDER_SELECT + " WHERE o.advertiser = ? ORDER BY o.loaded_at DESC, o.order_id", (name,)).fetchall()
    if not orders:
        return page(NOT_FOUND_BODY, what="Advertiser", page_title="Not found", status=404)
    crumbs = [("Advertisers", "/"), (name, None)]
    return page(ADVERTISER_BODY, crumbs=crumbs, page_title=name, name=name, orders=orders, show_advertiser=False)


@app.get("/orders")
def orders_page():
    conn = oms_db.connect()
    orders = conn.execute(ORDER_SELECT + " ORDER BY o.loaded_at DESC, o.order_id").fetchall()
    ready = sum(1 for o in orders if o["status"] in push.PUSHABLE)
    return page(ORDERS_BODY, nav="ord", page_title="Orders", crumbs=[("Orders", None)],
                orders=orders, ready=ready, show_advertiser=True)


@app.get("/orders/<order_id>")
def order_detail(order_id):
    conn = oms_db.connect()
    order = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
    if order is None:
        return page(NOT_FOUND_BODY, what="Order", page_title="Not found", status=404)
    campaigns = conn.execute(
        """SELECT c.*, (SELECT COUNT(*) FROM line_items l WHERE l.campaign_pk = c.campaign_pk) AS li_count
           FROM campaigns c WHERE c.order_id = ? ORDER BY c.campaign_pk""", (order_id,)).fetchall()
    log = conn.execute("SELECT * FROM audit_log WHERE order_id = ? ORDER BY id", (order_id,)).fetchall()
    pushed = conn.execute("SELECT * FROM dsp_pushes WHERE order_id = ?", (order_id,)).fetchone()
    crumbs = [("Advertisers", "/"),
              (order["advertiser"], "/advertiser?" + urlencode({"name": order["advertiser"]})),
              (f"Order {order_id}", None)]
    return page(ORDER_BODY, crumbs=crumbs, page_title=f"Order {order_id}", o=order,
                campaigns=campaigns, log=log, pushed=pushed)


@app.get("/campaigns/<int:campaign_pk>")
def campaign_page(campaign_pk):
    conn = oms_db.connect()
    campaign = conn.execute("SELECT * FROM campaigns WHERE campaign_pk = ?", (campaign_pk,)).fetchone()
    if campaign is None:
        return page(NOT_FOUND_BODY, what="Campaign", page_title="Not found", status=404)
    order = conn.execute("SELECT * FROM orders WHERE order_id = ?", (campaign["order_id"],)).fetchone()
    items = conn.execute("SELECT * FROM line_items WHERE campaign_pk = ? ORDER BY line_item_id", (campaign_pk,)).fetchall()
    crumbs = [("Advertisers", "/"),
              (order["advertiser"], "/advertiser?" + urlencode({"name": order["advertiser"]})),
              (f"Order {order['order_id']}", f"/orders/{order['order_id']}"), (campaign["name"], None)]
    return page(CAMPAIGN_BODY, crumbs=crumbs, page_title="Campaign", c=campaign, o=order, items=items)


def _optional_number(text, label, maximum=None):
    """Empty means not set. Otherwise a number above 0."""
    text = (text or "").strip()
    if not text:
        return None
    try:
        value = float(text)
    except ValueError:
        raise ValueError(f"{label} must be a number")
    if not 0 < value < float("inf") or (maximum and value > maximum):
        raise ValueError(f"{label} must be above 0" + (f" and at most {maximum}" if maximum else ""))
    return value


TYPES = {
    "OpenExchange": "2 line items, 50/50: without and with audience",
    "Standard": "1 line item per active publisher",
}


def _read_frequency_cap(text):
    """Empty means use the order's cap. Otherwise a whole number, 1 or more."""
    text = (text or "").strip()
    if not text:
        return None
    if not text.isdecimal() or int(text) < 1:
        raise ValueError("Frequency cap must be a whole number, 1 or more")
    return int(text)


def _read_publisher_form(form):
    """Turn the Products form into rows, or raise ValueError with the reason."""
    active = set(form.getlist("active"))
    raw = [(n, d, p, c, n in active) for n, d, p, c in zip(
        form.getlist("name"), form.getlist("deal_id"), form.getlist("pct"), form.getlist("cpm"))]
    new_name = form.get("new_name", "").strip()
    if new_name:
        if not new_name.isalnum():
            raise ValueError("Publisher name can use letters and numbers only, without spaces")
        if new_name.lower() in {r[0].lower() for r in raw}:
            raise ValueError(f"Publisher {new_name} already exists")
        raw.append((new_name, form.get("new_deal_id", ""), form.get("new_pct", ""),
                    form.get("new_cpm", ""), "new_active" in form))

    rows = [(name, deal.strip(), _optional_number(pct, f"{name} share %", 100),
             _optional_number(cpm, f"{name} CPM"), is_active)
            for name, deal, pct, cpm, is_active in raw]
    if any(not r[1] for r in rows):
        raise ValueError("Every publisher needs a deal ID")
    shares = [r[2] for r in rows if r[4]]
    if not shares:
        raise ValueError("At least one publisher must be active")
    if any(x is not None for x in shares):
        if any(x is None for x in shares):
            raise ValueError("Fill Share % for every active publisher, or leave all of them empty")
        if abs(sum(shares) - 100) > 0.001:
            raise ValueError(f"Active shares must total 100, but they total {sum(shares):g}")
    return rows


@app.get("/products")
def products_page():
    conn = oms_db.connect()
    caps = dict(conn.execute("SELECT product, frequency_cap FROM product_settings").fetchall())
    products = {n: (t, TYPES[t]) for n, t in oms_db.product_types(conn).items()}
    return page(PRODUCTS_BODY, nav="prod", page_title="Products", crumbs=[("Products", None)],
                products=products, caps=caps, types=TYPES)


@app.post("/products")
def add_product():
    name = request.form.get("name", "").strip()
    kind = request.form.get("type")
    conn = oms_db.connect()
    if not name.isalnum() or kind not in TYPES:
        return _redirect_back("/products", "Not added. Use letters and numbers only, without spaces", "err")
    if name.lower() in {n.lower() for n in oms_db.product_types(conn)}:
        return _redirect_back("/products", f"Not added. {name} already exists", "err")
    with conn:
        conn.execute("INSERT INTO products (name, type) VALUES (?, ?)", (name, kind))
    oms_db.log_event(conn, None, "PRODUCT_ADDED", f"{name} ({kind})")
    return _redirect_back(f"/products/{name}", f"{name} added", "ok")


@app.post("/products/<product>/delete")
def delete_product(product):
    conn = oms_db.connect()
    if product not in oms_db.product_types(conn):
        return redirect("/products")
    with conn:
        for table, column in (("publishers", "product"), ("product_settings", "product"), ("products", "name")):
            conn.execute(f"DELETE FROM {table} WHERE {column} = ?", (product,))
    oms_db.log_event(conn, None, "PRODUCT_DELETED", product)
    return _redirect_back("/products", f"{product} deleted", "ok")


@app.get("/products/<product>")
def product_page(product):
    if product not in oms_db.product_types(oms_db.connect()):
        return page(NOT_FOUND_BODY, nav="prod", what="Product", page_title="Not found", status=404)
    conn = oms_db.connect()
    publishers = conn.execute("SELECT * FROM publishers WHERE product = ? ORDER BY sort_order", (product,)).fetchall()
    kind = oms_db.product_types(conn)[product]
    row = conn.execute("SELECT frequency_cap, audience FROM product_settings WHERE product = ?", (product,)).fetchone()
    return page(PRODUCT_BODY, nav="prod", page_title=product,
                crumbs=[("Products", "/products"), (product, None)], product=product,
                about=TYPES[kind], ptype=kind, cap=row[0] if row else None, audience=row[1] if row else None, publishers=publishers)


@app.post("/products/<product>")
def save_product(product):
    if product not in oms_db.product_types(oms_db.connect()):
        return redirect("/products")
    here = f"/products/{product}"
    try:
        cap = _read_frequency_cap(request.form.get("frequency_cap"))
        kind = oms_db.product_types(oms_db.connect())[product]
        rows = _read_publisher_form(request.form) if kind == "Standard" else []
    except ValueError as err:
        return _redirect_back(here, f"Not saved. {err}", "err")
    conn = oms_db.connect()
    with conn:  # all-or-nothing
        conn.execute("INSERT OR REPLACE INTO product_settings (product, frequency_cap, audience) VALUES (?, ?, ?)",
                     (product, cap, request.form.get("audience", "").strip() or None))
        for position, (name, deal, pct, cpm, is_active) in enumerate(rows, start=1):
            conn.execute(
                """INSERT INTO publishers (product, name, deal_id, active, sort_order, pct, cpm)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(product, name) DO UPDATE SET deal_id = excluded.deal_id,
                       active = excluded.active, pct = excluded.pct, cpm = excluded.cpm""",
                (product, name, deal, int(is_active), position, pct, cpm))
    oms_db.log_event(conn, None, "PRODUCT_SAVED", f"{product} saved, frequency cap {cap or 'from order'}")
    return _redirect_back(here, f"{product} saved", "ok")


@app.get("/search")
def search_page():
    q = (request.args.get("q") or "").strip()
    if not q:
        return redirect("/")
    like = f"%{q}%"
    conn = oms_db.connect()
    results = {
        "advertisers": conn.execute(
            "SELECT DISTINCT advertiser FROM orders WHERE advertiser LIKE ? ORDER BY advertiser LIMIT 50",
            (like,)).fetchall(),
        "orders": conn.execute(
            "SELECT * FROM orders WHERE order_id LIKE ? OR advertiser LIKE ? ORDER BY loaded_at DESC LIMIT 50",
            (like, like)).fetchall(),
        "campaigns": conn.execute(
            "SELECT * FROM campaigns WHERE name LIKE ? OR dsp_campaign_id LIKE ? ORDER BY campaign_pk LIMIT 50",
            (like, like)).fetchall(),
        "line_items": conn.execute(
            """SELECT * FROM line_items WHERE name LIKE ? OR dsp_line_item_id LIKE ? OR publisher LIKE ?
               OR deal_id LIKE ? ORDER BY line_item_id LIMIT 50""", (like, like, like, like)).fetchall(),
    }
    total = sum(len(v) for v in results.values())
    return page(SEARCH_BODY, page_title="Search", crumbs=[("Search", None)], r=results, total=total)


@app.post("/orders/<order_id>/push")
def push_one(order_id):
    ok, message = push.push_order(oms_db.connect(), order_id)
    return _redirect_back(url_for("order_detail", order_id=order_id), message, "ok" if ok else "err")


@app.post("/push-all")
def push_everything():
    pushed, failed, messages = push.push_all_ready(oms_db.connect())
    if pushed == 0 and failed == 0:
        text, kind = "No orders are ready to push.", "ok"
    else:
        text = f"{pushed} order(s) pushed, {failed} failed."
        if failed:
            text += " " + " | ".join(m for m in messages if "pushed to the DSP:" not in m and "recovered" not in m)
        kind = "err" if failed else "ok"
    return _redirect_back(url_for("orders_page"), text, kind)


# ---------------------------------------------------------------- the API
@app.post("/api/orders")
def api_create_orders():
    data = request.get_json(silent=True)
    if isinstance(data, dict) and "orders" in data:
        raw, source = data["orders"], str(data.get("source") or "api")
    elif isinstance(data, dict):
        raw, source = [data], "api"
    else:
        raw, source = data, "api"
    if not isinstance(raw, list) or not raw or not all(isinstance(x, dict) for x in raw):
        return jsonify({"error": "Send one order, or a list of orders, as JSON"}), 400

    orders = [ingest.order_from_json(d, position) for position, d in enumerate(raw, start=1)]
    result = ingest.ingest_orders(oms_db.connect(), orders, source_file=source)
    saved = len(result["saved"])
    code = 201 if saved == result["checked"] else (422 if saved == 0 else 207)
    return jsonify(result), code


@app.get("/api/orders/<order_id>")
def api_get_order(order_id):
    conn = oms_db.connect()
    order = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
    if order is None:
        return jsonify({"error": f"Order {order_id} not found"}), 404
    result = dict(order)
    result["media"] = [dict(m) for m in conn.execute(
        "SELECT media_type, product, pct FROM order_media WHERE order_id = ? ORDER BY rowid", (order_id,))]
    result["campaigns"] = []
    for c in conn.execute("SELECT * FROM campaigns WHERE order_id = ? ORDER BY campaign_pk", (order_id,)):
        entry = dict(c)
        entry["line_items"] = [dict(i) for i in conn.execute(
            "SELECT * FROM line_items WHERE campaign_pk = ? ORDER BY line_item_id", (c["campaign_pk"],))]
        result["campaigns"].append(entry)
    pushed = conn.execute("SELECT dsp_advertiser_id FROM dsp_pushes WHERE order_id = ?", (order_id,)).fetchone()
    result["dsp_advertiser_id"] = pushed["dsp_advertiser_id"] if pushed else None
    return jsonify(result)


@app.get("/health")
def health():
    return jsonify({"status": "ok"})


if __name__ == "__main__":
    try:
        oms_db.connect()   # makes sure the database and tables exist
    except oms_db.SchemaOutOfDate as err:
        print(f"ERROR: {err}")
        sys.exit(1)
    print(f"OMS is running at http://localhost:{PORT}")
    print(f"It will push to the DSP at {push.DSP_URL}")
    print("Leave this window open. Press Ctrl+C to stop it.")
    app.run(host="127.0.0.1", port=PORT, debug=False)
