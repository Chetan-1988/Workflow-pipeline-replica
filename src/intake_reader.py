"""Phase 1: read order_intake.xlsx and return one clean record per order.

This file only READS and tidies. It does not judge whether the data is
correct. That is Phase 2 (validation).
"""
import sys
from datetime import date, datetime
from openpyxl import load_workbook

SHEET_NAME = "Orders"

EXPECTED_HEADERS = [
    "Order ID", "Advertiser Name", "DSP Platform", "Flight Start", "Flight End",
    "Total Impressions", "CPM (USD)", "Frequency Cap Per Day",
    "Audience Targeting", "Geo Targeting",
    "Media 1 Type", "Media 1 Product", "Media 1 %",
    "Media 2 Type", "Media 2 Product", "Media 2 %",
    "Media 3 Type", "Media 3 Product", "Media 3 %",
]


class IntakeError(Exception):
    """Raised when the Excel file itself is not in the expected shape."""


def _clean_text(value):
    """Return stripped text, or None if the cell is empty."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _clean_date(value):
    """Return a date if possible. Otherwise return the raw text so that
    Phase 2 can report it clearly."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        return text


def _clean_number(value):
    """Return a number if possible, otherwise the raw text (Phase 2 reports it)."""
    if value is None or str(value).strip() == "":
        return None
    if isinstance(value, (int, float)):
        return value
    try:
        return float(str(value).replace(",", "").strip())
    except ValueError:
        return str(value).strip()


def _clean_percent(value):
    """Accept 0.3 or '30%' and return 0.3. Blank stays None."""
    if value is None or str(value).strip() == "":
        return None
    if isinstance(value, (int, float)):
        return value
    text = str(value).strip()
    try:
        if text.endswith("%"):
            return float(text[:-1]) / 100
        return float(text)
    except ValueError:
        return text


def read_orders(path):
    """Read the intake file and return a list of order records (dicts)."""
    try:
        workbook = load_workbook(path, data_only=True)
    except FileNotFoundError:
        raise IntakeError(f"File not found: {path}")
    except PermissionError:
        raise IntakeError(f"Cannot open {path}. Is it open in Excel? Close it and retry.")

    if SHEET_NAME not in workbook.sheetnames:
        raise IntakeError(f"Tab '{SHEET_NAME}' not found. Tabs in file: {workbook.sheetnames}")

    sheet = workbook[SHEET_NAME]
    header_row = [_clean_text(c.value) for c in sheet[1]]
    missing = [h for h in EXPECTED_HEADERS if h not in header_row]
    if missing:
        raise IntakeError(f"Missing column(s) in row 1: {missing}")
    col = {name: header_row.index(name) for name in EXPECTED_HEADERS}

    orders = []
    for row_number, row in enumerate(sheet.iter_rows(min_row=2, values_only=True), start=2):
        if all(_clean_text(v) is None for v in row):
            continue  # completely empty row

        def get(name):
            return row[col[name]] if col[name] < len(row) else None

        media = []
        for n in (1, 2, 3):
            m_type = _clean_text(get(f"Media {n} Type"))
            m_product = _clean_text(get(f"Media {n} Product"))
            m_pct = _clean_percent(get(f"Media {n} %"))
            if m_type or m_product or m_pct is not None:
                media.append({"slot": n, "type": m_type, "product": m_product, "pct": m_pct})

        orders.append({
            "excel_row": row_number,
            "order_id": _clean_text(get("Order ID")),
            "advertiser": _clean_text(get("Advertiser Name")),
            "dsp": _clean_text(get("DSP Platform")),
            "flight_start": _clean_date(get("Flight Start")),
            "flight_end": _clean_date(get("Flight End")),
            "total_impressions": _clean_number(get("Total Impressions")),
            "cpm": _clean_number(get("CPM (USD)")),
            "frequency_cap_per_day": _clean_number(get("Frequency Cap Per Day")),
            "audience_targeting": _clean_text(get("Audience Targeting")),
            "geo_targeting": _clean_text(get("Geo Targeting")),
            "media": media,
        })
    return orders


if __name__ == "__main__":
    file_path = sys.argv[1] if len(sys.argv) > 1 else "sample_orders/order_intake.xlsx"
    try:
        found = read_orders(file_path)
    except IntakeError as err:
        print(f"ERROR: {err}")
        sys.exit(1)

    print(f"Read {len(found)} order(s) from {file_path}\n")
    for o in found:
        print(f"Excel row {o['excel_row']}: Order {o['order_id']} | {o['advertiser']} | {o['dsp']}")
        print(f"  Flight: {o['flight_start']} to {o['flight_end']}")
        print(f"  Impressions: {o['total_impressions']} | CPM: {o['cpm']} | Freq cap/day: {o['frequency_cap_per_day']}")
        print(f"  Audience: {o['audience_targeting']} | Geo: {o['geo_targeting']}")
        for m in o["media"]:
            pct = "blank (equal split)" if m["pct"] is None else m["pct"]
            print(f"  Media {m['slot']}: {m['type']} / {m['product']} / {pct}")
