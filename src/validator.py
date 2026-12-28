"""Phase 2: check every order read from the intake file.

validate_orders() returns (valid_orders, errors).
An order is accepted only if it has zero errors. A bad order never
stops the good ones from being accepted.
"""
import sys
from datetime import date

from intake_reader import read_orders, IntakeError

DSP_PLATFORMS = {"Yahoo DSP", "GroundTruth", "Other"}
MEDIA_TYPES = {"Display", "Video", "Native", "Audio"}
PRODUCTS = {"OpenExchange", "Standard"}


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def validate_order(order, products=PRODUCTS):
    """Return a list of error messages for one order (empty list = good)."""
    errors = []

    # --- required text fields ---
    required_text = [
        ("order_id", "Order ID"),
        ("advertiser", "Advertiser Name"),
        ("dsp", "DSP Platform"),
        ("geo_targeting", "Geo Targeting"),
    ]
    for key, label in required_text:
        if not order[key]:
            errors.append(f"{label} is missing")

    if order["dsp"] and order["dsp"] not in DSP_PLATFORMS:
        errors.append(f"DSP Platform '{order['dsp']}' is not one of {sorted(DSP_PLATFORMS)}")

    # --- dates ---
    start, end = order["flight_start"], order["flight_end"]
    for label, value in (("Flight Start", start), ("Flight End", end)):
        if value is None:
            errors.append(f"{label} is missing")
        elif not isinstance(value, date):
            errors.append(f"{label} '{value}' is not a valid date (use yyyy-mm-dd)")
    if isinstance(start, date) and isinstance(end, date) and end <= start:
        errors.append("Flight End must be after Flight Start")

    # --- numbers ---
    imps = order["total_impressions"]
    if imps is None:
        errors.append("Total Impressions is missing")
    elif not _is_number(imps):
        errors.append(f"Total Impressions '{imps}' is not a number")
    elif imps <= 0 or imps != int(imps):
        errors.append("Total Impressions must be a positive whole number")

    for key, label in (("cpm", "CPM (USD)"), ("frequency_cap_per_day", "Frequency Cap Per Day")):
        value = order[key]
        if value is None:
            if key != "frequency_cap_per_day":  # may come from the product
                errors.append(f"{label} is missing")
        elif not _is_number(value):
            errors.append(f"{label} '{value}' is not a number")
        elif value <= 0:
            errors.append(f"{label} must be a positive number")

    # --- media rows ---
    media = order["media"]
    if not media:
        errors.append("At least one media type is required")

    seen_types = set()
    for m in media:
        slot = m["slot"]
        if not m["type"]:
            errors.append(f"Media {slot} Type is missing")
        elif m["type"] not in MEDIA_TYPES:
            errors.append(f"Media {slot} Type '{m['type']}' is not one of {sorted(MEDIA_TYPES)}")
        elif m["type"] in seen_types:
            errors.append(f"Media type '{m['type']}' is used more than once")
        else:
            seen_types.add(m["type"])

        if not m["product"]:
            errors.append(f"Media {slot} Product is missing")
        elif m["product"] not in products:
            errors.append(f"Media {slot} Product '{m['product']}' is not one of {sorted(products)}")

    # --- percentages: all blank (equal split) or all filled and totalling 100% ---
    if media:
        pcts = [m["pct"] for m in media]
        blanks = [p for p in pcts if p is None]
        if blanks and len(blanks) != len(pcts):
            errors.append("Media % must be either all blank (equal split) or all filled in")
        elif not blanks:
            bad = [p for p in pcts if not _is_number(p)]
            if bad:
                errors.append(f"Media % value '{bad[0]}' is not a number")
            elif any(p <= 0 for p in pcts):
                errors.append("Each Media % must be greater than 0")
            elif round(sum(pcts), 6) != 1:
                errors.append(f"Media % total {sum(pcts) * 100:.1f}% but must be exactly 100%")

    return errors


def validate_orders(orders, products=PRODUCTS):
    """Validate all orders. Returns (valid_orders, errors).
    Each error is a dict: excel_row, order_id, message."""
    errors = []
    valid = []

    # duplicate Order IDs across the file
    id_rows = {}
    for o in orders:
        if o["order_id"]:
            id_rows.setdefault(o["order_id"], []).append(o["excel_row"])

    for o in orders:
        messages = validate_order(o, products)
        rows = id_rows.get(o["order_id"], [])
        if len(rows) > 1:
            messages.append(f"Order ID '{o['order_id']}' appears more than once (rows {rows})")
        if messages:
            for msg in messages:
                errors.append({"excel_row": o["excel_row"], "order_id": o["order_id"], "message": msg})
        else:
            valid.append(o)
    return valid, errors


def print_report(total, valid, errors):
    print(f"Checked {total} order(s): {len(valid)} valid, {total - len(valid)} rejected.\n")
    for e in errors:
        print(f"  Row {e['excel_row']}, Order {e['order_id']}: {e['message']}")
    if errors:
        print()
    for o in valid:
        print(f"  OK  Row {o['excel_row']}, Order {o['order_id']} ({o['advertiser']})")


def _selftest_orders():
    def media(*items):
        return [{"slot": i + 1, "type": t, "product": p, "pct": pct} for i, (t, p, pct) in enumerate(items)]

    good = {
        "excel_row": 2, "order_id": "2001", "advertiser": "Mama Earth", "dsp": "GroundTruth",
        "flight_start": date(2027, 2, 1), "flight_end": date(2027, 2, 28),
        "total_impressions": 1000000, "cpm": 3.5, "frequency_cap_per_day": 5,
        "audience_targeting": "Skincare buyers", "geo_targeting": "India",
        "media": media(("Video", "OpenExchange", 0.3), ("Display", "Standard", 0.7)),
    }
    bad = dict(good, excel_row=3, order_id="2002", dsp="Google",
               flight_start=date(2027, 3, 10), flight_end=date(2027, 3, 1),
               total_impressions=1000.5, cpm=-2, audience_targeting=None,
               media=media(("Video", "OpenExchange", 0.5), ("Video", "Standard", 0.3)))
    dup_a = dict(good, excel_row=4, order_id="2003")
    dup_b = dict(good, excel_row=5, order_id="2003")  # same Order ID as row 4
    return [good, bad, dup_a, dup_b]


if __name__ == "__main__":
    args = sys.argv[1:]
    if args and args[0] == "--selftest":
        all_orders = _selftest_orders()
        print("SELF-TEST with made-up orders (1 good, 1 with many mistakes, 2 with the same Order ID)\n")
    else:
        file_path = args[0] if args else "sample_orders/order_intake.xlsx"
        try:
            all_orders = read_orders(file_path)
        except IntakeError as err:
            print(f"ERROR: {err}")
            sys.exit(1)
        print(f"Validating {file_path}\n")

    ok_orders, problems = validate_orders(all_orders)
    print_report(len(all_orders), ok_orders, problems)
    sys.exit(1 if problems else 0)
