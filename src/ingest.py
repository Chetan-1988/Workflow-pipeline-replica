"""One shared front door for new orders.

The Excel runner, the OMS API and (later) the AOS page all use this, so
every order goes through exactly the same steps:
  validate -> save to the OMS database -> create its line items
"""
import oms_db
import line_items
import intake_reader as reader
from validator import validate_orders


def order_from_json(data, position):
    """Turn an order sent as JSON into the same shape the Excel reader produces."""
    media = []
    for n, m in enumerate(data.get("media") or [], start=1):
        if not isinstance(m, dict):
            continue
        entry = {
            "slot": m.get("slot", n),
            "type": reader._clean_text(m.get("type")),
            "product": reader._clean_text(m.get("product")),
            "pct": reader._clean_percent(m.get("pct")),
        }
        if entry["type"] or entry["product"] or entry["pct"] is not None:
            media.append(entry)
    return {
        "excel_row": position,   # for JSON orders this is the position in the list
        "order_id": reader._clean_text(data.get("order_id")),
        "advertiser": reader._clean_text(data.get("advertiser")),
        "dsp": reader._clean_text(data.get("dsp")),
        "flight_start": reader._clean_date(data.get("flight_start")),
        "flight_end": reader._clean_date(data.get("flight_end")),
        "total_impressions": reader._clean_number(data.get("total_impressions")),
        "cpm": reader._clean_number(data.get("cpm")),
        "frequency_cap_per_day": reader._clean_number(data.get("frequency_cap_per_day")),
        "audience_targeting": reader._clean_text(data.get("audience_targeting")),
        "geo_targeting": reader._clean_text(data.get("geo_targeting")),
        "media": media,
    }


def ingest_orders(conn, orders, source_file=""):
    """Validate, save and create line items for a list of orders.
    A bad order never stops the good ones."""
    valid, errors = validate_orders(orders, set(oms_db.product_types(conn)))

    rejected = {}
    for e in errors:
        entry = rejected.setdefault(
            e["excel_row"], {"row": e["excel_row"], "order_id": e["order_id"], "problems": []}
        )
        entry["problems"].append(e["message"])

    saved, refused = [], []
    for order in valid:
        ok, message = oms_db.add_order(conn, order, source_file=source_file)
        if not ok:
            refused.append({"order_id": order["order_id"], "message": message})
            continue
        li_ok, li_message = line_items.create_line_items(conn, order["order_id"])
        count = conn.execute(
            "SELECT COUNT(*) FROM line_items WHERE order_id = ?", (order["order_id"],)
        ).fetchone()[0]
        saved.append({
            "order_id": order["order_id"], "message": message,
            "line_items": count, "line_items_ok": li_ok, "line_items_message": li_message,
        })

    return {
        "checked": len(orders),
        "saved": saved,
        "refused": refused,
        "rejected": list(rejected.values()),
    }
