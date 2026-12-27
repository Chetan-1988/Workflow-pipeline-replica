"""Reads an Excel order file and sends every order through the OMS front door:
validate -> save -> create line items.

Usage:
  python src\\run_intake.py                 (uses sample_orders\\order_intake.xlsx)
  python src\\run_intake.py "other_file.xlsx"
  python src\\run_intake.py --show          (print what is in the database)
"""
import sys

import ingest
import line_items
import oms_db
from intake_reader import read_orders, IntakeError


def main():
    args = sys.argv[1:]
    try:
        conn = oms_db.connect()
    except oms_db.SchemaOutOfDate as err:
        print(f"ERROR: {err}")
        return 1

    if args and args[0] == "--show":
        oms_db.show_all(conn)
        print()
        line_items.show_line_items(conn)
        return 0

    file_path = args[0] if args else "sample_orders/order_intake.xlsx"
    try:
        orders = read_orders(file_path)
    except IntakeError as err:
        print(f"ERROR: {err}")
        return 1

    print(f"Reading {file_path}\n")
    result = ingest.ingest_orders(conn, orders, source_file=file_path)
    print(f"Checked {result['checked']} order(s)\n")

    for item in result["saved"]:
        print(f"  SAVED    {item['message']} | {item['line_items']} line item(s) created")
        if not item["line_items_ok"]:
            print(f"           WARNING: {item['line_items_message']}")
    for item in result["refused"]:
        print(f"  REFUSED  {item['message']}")
    for item in result["rejected"]:
        print(f"  REJECTED Row {item['row']}, Order {item['order_id']}:")
        for problem in item["problems"]:
            print(f"             - {problem}")

    saved = len(result["saved"])
    print(f"\nDone: {saved} saved, {result['checked'] - saved} not saved.")
    return 0 if saved == result["checked"] else 1


if __name__ == "__main__":
    sys.exit(main())
