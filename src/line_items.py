"""Phase 4: turn each saved order into DSP line items.

Rules (copied from the Excel template, plus the publisher rule):
  OpenExchange -> 2 line items per media type, 50/50, same frequency cap:
                  _NoAudience (no targeting) and _WithAudience (order's audience)
  Standard     -> 1 line item per active publisher (Netflix, Hulu, Fubo, Philo),
                  equal split, each with its own deal ID, no audience targeting
  Name         -> Advertiser_OrderID_Product_Media_DSP + suffix
  Budget       -> impressions / 1000 x CPM
Totals always match the order exactly: any rounding leftover goes to the
last line item.
"""
import sys
from decimal import Decimal, ROUND_HALF_UP

import oms_db

OPENEXCHANGE_VARIANTS = [("NoAudience", False), ("WithAudience", True)]


class LineItemError(Exception):
    """Raised when line items cannot be built or fail a check."""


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


def build_line_items(order, media_rows, publishers):
    """Pure calculation (no database). Returns a list of line item dicts."""
    days = order["flight_days"]
    cpm = Decimal(str(order["cpm"]))
    total_budget = _money(str(order["total_budget"]))
    media_amounts = _allocate_media(order["total_impressions"], [m["pct"] for m in media_rows])

    items = []
    for m, m_imps in zip(media_rows, media_amounts):
        base = f"{order['advertiser']}_{order['order_id']}_{m['product']}_{m['media_type']}_{order['dsp']}"

        if m["product"] == "OpenExchange":
            for (suffix, uses_audience), imps in zip(OPENEXCHANGE_VARIANTS, _split_equal(m_imps, 2)):
                items.append({
                    "name": f"{base}_{suffix}", "media_type": m["media_type"], "product": m["product"],
                    "variant": suffix, "publisher": None, "deal_id": None,
                    "audience_targeting": order["audience_targeting"] if uses_audience else None,
                    "impressions": imps,
                })
        elif m["product"] == "Standard":
            if not publishers:
                raise LineItemError("Standard product needs at least one active publisher, but none are set up")
            for pub, imps in zip(publishers, _split_equal(m_imps, len(publishers))):
                items.append({
                    "name": f"{base}_{pub['name']}", "media_type": m["media_type"], "product": m["product"],
                    "variant": "Publisher", "publisher": pub["name"], "deal_id": pub["deal_id"],
                    "audience_targeting": None,
                    "impressions": imps,
                })
        else:
            raise LineItemError(f"Unknown product '{m['product']}'")

    running = Decimal("0")
    for index, item in enumerate(items):
        if index < len(items) - 1:
            budget = _money(Decimal(item["impressions"]) / 1000 * cpm)
            running += budget
        else:
            budget = total_budget - running      # leftover cents go to the last one
        item["budget"] = budget
        item["daily_impressions"] = round(item["impressions"] / days, 2)
        item["daily_budget"] = _money(budget / days)
        item["frequency_cap_per_day"] = order["frequency_cap_per_day"]
        item["flight_start"] = order["flight_start"]
        item["flight_end"] = order["flight_end"]
    return items


def check_totals(order, items):
    """QA checks, like the QA tab in your Excel template."""
    if not items:
        raise LineItemError("No line items were produced")
    if sum(i["impressions"] for i in items) != order["total_impressions"]:
        raise LineItemError("Line item impressions do not add up to the order total")
    if sum(i["budget"] for i in items) != _money(str(order["total_budget"])):
        raise LineItemError("Line item budgets do not add up to the order total")
    names = [i["name"] for i in items]
    if len(set(names)) != len(names):
        raise LineItemError("Duplicate line item names were produced")
    if any(i["impressions"] <= 0 for i in items):
        raise LineItemError("A line item has zero impressions (order is too small to split)")


def create_line_items(conn, order_id):
    """Create and save the line items for one order. Returns (True/False, message)."""
    order = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
    if order is None:
        return False, f"Order {order_id} not found"

    existing = conn.execute("SELECT COUNT(*) FROM line_items WHERE order_id = ?", (order_id,)).fetchone()[0]
    if existing or order["status"] != "RECEIVED":
        message = f"Order {order_id} already has status {order['status']}, so line items were not created again"
        oms_db.log_event(conn, order_id, "LINE_ITEMS_REFUSED", message)
        return False, message

    media_rows = conn.execute(
        "SELECT media_type, product, pct FROM order_media WHERE order_id = ? ORDER BY rowid", (order_id,)
    ).fetchall()
    publishers = conn.execute(
        "SELECT name, deal_id FROM publishers WHERE active = 1 ORDER BY sort_order"
    ).fetchall()

    try:
        items = build_line_items(order, media_rows, publishers)
        check_totals(order, items)
        with conn:  # all-or-nothing
            for it in items:
                conn.execute(
                    """INSERT INTO line_items (order_id, name, media_type, product, variant, publisher,
                           deal_id, audience_targeting, frequency_cap_per_day, impressions, budget,
                           daily_impressions, daily_budget, flight_start, flight_end, status, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'READY', ?)""",
                    (order_id, it["name"], it["media_type"], it["product"], it["variant"], it["publisher"],
                     it["deal_id"], it["audience_targeting"], it["frequency_cap_per_day"], it["impressions"],
                     float(it["budget"]), it["daily_impressions"], float(it["daily_budget"]),
                     it["flight_start"], it["flight_end"], oms_db._now()),
                )
            conn.execute("UPDATE orders SET status = 'LINE_ITEMS_CREATED' WHERE order_id = ?", (order_id,))
            conn.execute(
                "INSERT INTO audit_log (logged_at, order_id, event, detail) VALUES (?, ?, ?, ?)",
                (oms_db._now(), order_id, "LINE_ITEMS_CREATED", f"{len(items)} line item(s) created"),
            )
    except (LineItemError, oms_db.sqlite3.Error) as err:
        message = f"Order {order_id}: line items not created. {err}"
        oms_db.log_event(conn, order_id, "LINE_ITEMS_FAILED", message)
        return False, message

    return True, f"Order {order_id}: {len(items)} line item(s) created"


def show_line_items(conn, order_id=None):
    """Print line items (for one order, or for all orders)."""
    query = "SELECT * FROM line_items"
    params = ()
    if order_id:
        query += " WHERE order_id = ?"
        params = (order_id,)
    rows = conn.execute(query + " ORDER BY line_item_id", params).fetchall()
    print(f"LINE ITEMS ({len(rows)})")
    for r in rows:
        extras = []
        if r["audience_targeting"]:
            extras.append(f"audience: {r['audience_targeting']}")
        if r["deal_id"]:
            extras.append(f"deal: {r['deal_id']}")
        extra_text = (" | " + " | ".join(extras)) if extras else ""
        print(f"  {r['name']}")
        print(f"      {r['impressions']:,} impressions | {float(r['budget']):,.2f} USD | "
              f"freq cap {r['frequency_cap_per_day']}/day{extra_text}")
    print(f"  TOTAL: {sum(r['impressions'] for r in rows):,} impressions | "
          f"{sum(float(r['budget']) for r in rows):,.2f} USD")


if __name__ == "__main__":
    connection = oms_db.connect()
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
