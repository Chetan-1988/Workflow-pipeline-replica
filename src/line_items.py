"""Turn each saved order into campaigns and line items.

Structure:  order -> one campaign per media type -> line items

Rules (copied from the Excel template, plus the publisher rule):
  OpenExchange -> 2 line items in the campaign, 50/50, same frequency cap:
                  _NoAudience (no targeting) and _WithAudience (order's audience)
  Standard     -> 1 line item per active publisher (Netflix, Hulu, Fubo, Philo),
                  equal split, each with its own deal ID, no audience targeting
  Names        -> Campaign: Advertiser_OrderID_Product_Media_DSP
                  Line item: campaign name + suffix
  Budget       -> impressions / 1000 x CPM
Totals always match the order exactly: any rounding leftover goes to the
last line item.
"""
import sys
from decimal import Decimal, ROUND_HALF_UP

import oms_db

OPENEXCHANGE_VARIANTS = [("NoAudience", False), ("WithAudience", True)]


class LineItemError(Exception):
    """Raised when campaigns or line items cannot be built or fail a check."""


def _money(value):
    return Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _split_equal(total, parts):
    """Split a whole number into equal whole parts; leftover goes to the last."""
    base = total // parts
    return [base] * (parts - 1) + [total - base * (parts - 1)]


def _allocate_media(total, shares):
    """Split total impressions across media types by share; leftover to the last."""
    amounts = [int(round(total * s)) for s in shares[:-1]]
    amounts.append(total - sum(amounts))
    return amounts


def build_campaigns(order, media_rows, all_publishers, types):
    """Pure calculation (no database). Returns a list of campaign dicts,
    each holding its line items."""
    days = order["flight_days"]
    cpm = Decimal(str(order["cpm"]))
    total_budget = _money(str(order["total_budget"]))
    media_amounts = _allocate_media(order["total_impressions"], [m["pct"] for m in media_rows])

    campaigns = []
    for m, m_imps in zip(media_rows, media_amounts):
        base = f"{order['advertiser']}_{order['order_id']}_{m['product']}_{m['media_type']}_{order['dsp']}"
        campaign = {
            "name": base, "media_type": m["media_type"], "product": m["product"],
            "share_pct": m["pct"], "impressions": m_imps, "line_items": [],
        }

        kind = types.get(m["product"])
        publishers = [p for p in all_publishers if p["product"] == m["product"]]
        if kind == "OpenExchange":
            for (suffix, uses_audience), imps in zip(OPENEXCHANGE_VARIANTS, _split_equal(m_imps, 2)):
                campaign["line_items"].append({
                    "name": f"{base}_{suffix}", "media_type": m["media_type"], "product": m["product"],
                    "variant": suffix, "publisher": None, "deal_id": None,
                    "audience_targeting": order["audience_targeting"] if uses_audience else None,
                    "impressions": imps,
                })
        elif kind == "Standard":
            if not publishers:
                raise LineItemError(f"{m['product']} needs at least one active publisher, but none are set up")
            if publishers[0]["pct"] is None:
                splits = _split_equal(m_imps, len(publishers))
            else:  # the Share % set on the Products page
                splits = _allocate_media(m_imps, [p["pct"] / 100 for p in publishers])
            for pub, imps in zip(publishers, splits):
                campaign["line_items"].append({
                    "name": f"{base}_{pub['name']}", "media_type": m["media_type"], "product": m["product"],
                    "variant": "Publisher", "publisher": pub["name"], "deal_id": pub["deal_id"],
                    "audience_targeting": None,
                    "impressions": imps,
                    "cpm": pub["cpm"],
                })
        else:
            raise LineItemError(f"Unknown product '{m['product']}'")
        campaigns.append(campaign)

    all_items = [item for c in campaigns for item in c["line_items"]]
    # A line item uses its publisher's CPM if one is set, else the order CPM
    custom = any(item.get("cpm") not in (None, order["cpm"]) for item in all_items)
    running = Decimal("0")
    for index, item in enumerate(all_items):
        item_cpm = Decimal(str(item["cpm"])) if item.get("cpm") else cpm
        item["custom_total"] = custom
        if custom or index < len(all_items) - 1:
            budget = _money(Decimal(item["impressions"]) / 1000 * item_cpm)
            running += budget
        else:
            budget = total_budget - running      # leftover cents go to the last one
        item["budget"] = budget
        item["daily_impressions"] = round(item["impressions"] / days, 2)
        item["daily_budget"] = _money(budget / days)
        item["frequency_cap_per_day"] = order["frequency_cap_per_day"]
        item["flight_start"] = order["flight_start"]
        item["flight_end"] = order["flight_end"]

    for c in campaigns:
        c["budget"] = sum(item["budget"] for item in c["line_items"])
    return campaigns


def check_totals(order, campaigns):
    """QA checks, like the QA tab in your Excel template."""
    items = [item for c in campaigns for item in c["line_items"]]
    if not campaigns or not items:
        raise LineItemError("No campaigns or line items were produced")
    if sum(i["impressions"] for i in items) != order["total_impressions"]:
        raise LineItemError("Line item impressions do not add up to the order total")
    custom = any(i["custom_total"] for i in items)
    if not custom and sum(i["budget"] for i in items) != _money(str(order["total_budget"])):
        raise LineItemError("Line item budgets do not add up to the order total")
    names = [c["name"] for c in campaigns] + [i["name"] for i in items]
    if len(set(names)) != len(names):
        raise LineItemError("Duplicate campaign or line item names were produced")
    if any(i["impressions"] <= 0 for i in items):
        raise LineItemError("A line item has zero impressions (order is too small to split)")


def create_line_items(conn, order_id):
    """Create and save the campaigns and line items for one order.
    Returns (True/False, message)."""
    order = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
    if order is None:
        return False, f"Order {order_id} not found"

    existing = conn.execute("SELECT COUNT(*) FROM campaigns WHERE order_id = ?", (order_id,)).fetchone()[0]
    if existing or order["status"] != "RECEIVED":
        message = f"Order {order_id} already has status {order['status']}, so campaigns were not created again"
        oms_db.log_event(conn, order_id, "LINE_ITEMS_REFUSED", message)
        return False, message

    media_rows = conn.execute(
        "SELECT media_type, product, pct FROM order_media WHERE order_id = ? ORDER BY rowid", (order_id,)
    ).fetchall()
    publishers = conn.execute(
        "SELECT product, name, deal_id, pct, cpm FROM publishers WHERE active = 1 ORDER BY sort_order"
    ).fetchall()

    try:
        campaigns = build_campaigns(order, media_rows, publishers, oms_db.product_types(conn))
        caps = dict(conn.execute("SELECT product, frequency_cap FROM product_settings").fetchall())
        audiences = dict(conn.execute("SELECT product, audience FROM product_settings").fetchall())
        for c in campaigns:  # the order wins; product settings only fill what is empty
            for it in c["line_items"]:
                if not order["frequency_cap_per_day"]:
                    if not caps.get(c["product"]):
                        raise LineItemError(f"Frequency cap is empty on the order and on product {c['product']}")
                    it["frequency_cap_per_day"] = caps[c["product"]]
                if it["variant"] != "NoAudience":  # stays untargeted
                    it["audience_targeting"] = order["audience_targeting"] or audiences.get(c["product"])
        check_totals(order, campaigns)
        item_count = sum(len(c["line_items"]) for c in campaigns)
        with conn:  # all-or-nothing
            for c in campaigns:
                cursor = conn.execute(
                    """INSERT INTO campaigns (order_id, name, media_type, product, share_pct, impressions,
                           budget, status, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, 'READY', ?)""",
                    (order_id, c["name"], c["media_type"], c["product"], c["share_pct"],
                     c["impressions"], float(c["budget"]), oms_db._now()),
                )
                campaign_pk = cursor.lastrowid
                for it in c["line_items"]:
                    conn.execute(
                        """INSERT INTO line_items (order_id, campaign_pk, name, media_type, product, variant,
                               publisher, deal_id, audience_targeting, frequency_cap_per_day, impressions,
                               budget, daily_impressions, daily_budget, flight_start, flight_end, status,
                               created_at)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'READY', ?)""",
                        (order_id, campaign_pk, it["name"], it["media_type"], it["product"], it["variant"],
                         it["publisher"], it["deal_id"], it["audience_targeting"], it["frequency_cap_per_day"],
                         it["impressions"], float(it["budget"]), it["daily_impressions"],
                         float(it["daily_budget"]), it["flight_start"], it["flight_end"], oms_db._now()),
                    )
            conn.execute("UPDATE orders SET status = 'LINE_ITEMS_CREATED', total_budget = ? WHERE order_id = ?",
                         (float(sum(c["budget"] for c in campaigns)), order_id))
            conn.execute(
                "INSERT INTO audit_log (logged_at, order_id, event, detail) VALUES (?, ?, ?, ?)",
                (oms_db._now(), order_id, "LINE_ITEMS_CREATED",
                 f"{len(campaigns)} campaign(s) and {item_count} line item(s) created"),
            )
    except (LineItemError, oms_db.sqlite3.Error) as err:
        message = f"Order {order_id}: campaigns not created. {err}"
        oms_db.log_event(conn, order_id, "LINE_ITEMS_FAILED", message)
        return False, message

    return True, f"Order {order_id}: {len(campaigns)} campaign(s) and {item_count} line item(s) created"


def show_line_items(conn, order_id=None):
    """Print campaigns and their line items (for one order, or for all orders)."""
    query = "SELECT * FROM campaigns"
    params = ()
    if order_id:
        query += " WHERE order_id = ?"
        params = (order_id,)
    campaigns = conn.execute(query + " ORDER BY campaign_pk", params).fetchall()
    total_imps, total_budget, count = 0, 0.0, 0
    print(f"CAMPAIGNS ({len(campaigns)})")
    for c in campaigns:
        print(f"  CAMPAIGN {c['name']}")
        print(f"      {c['media_type']} / {c['product']} | {c['impressions']:,} impressions | {float(c['budget']):,.2f} USD")
        for r in conn.execute("SELECT * FROM line_items WHERE campaign_pk = ? ORDER BY line_item_id", (c["campaign_pk"],)):
            extras = []
            if r["audience_targeting"]:
                extras.append(f"audience: {r['audience_targeting']}")
            if r["deal_id"]:
                extras.append(f"deal: {r['deal_id']}")
            extra_text = (" | " + " | ".join(extras)) if extras else ""
            print(f"        - {r['name']}")
            print(f"            {r['impressions']:,} impressions | {float(r['budget']):,.2f} USD | "
                  f"freq cap {r['frequency_cap_per_day']}/day{extra_text}")
            total_imps += r["impressions"]
            total_budget += float(r["budget"])
            count += 1
    print(f"  TOTAL: {count} line items | {total_imps:,} impressions | {total_budget:,.2f} USD")


if __name__ == "__main__":
    try:
        connection = oms_db.connect()
    except oms_db.SchemaOutOfDate as err:
        print(f"ERROR: {err}")
        sys.exit(1)
    if len(sys.argv) > 1 and sys.argv[1] == "--show":
        show_line_items(connection)
        sys.exit(0)

    waiting = connection.execute(
        "SELECT order_id FROM orders WHERE status = 'RECEIVED' ORDER BY loaded_at, order_id"
    ).fetchall()
    if not waiting:
        print("No orders are waiting for line items (none with status RECEIVED).")
        sys.exit(0)

    failures = 0
    for row in waiting:
        ok, msg = create_line_items(connection, row["order_id"])
        print(("CREATED " if ok else "FAILED  ") + msg)
        if ok:
            show_line_items(connection, row["order_id"])
        else:
            failures += 1
        print()
    sys.exit(1 if failures else 0)
