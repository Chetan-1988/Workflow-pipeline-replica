"""Runs Phases 1 to 3 together: read the Excel file, validate it,
and save the valid orders into the OMS database.

Usage:
  python src\\run_intake.py                 (uses sample_orders\\order_intake.xlsx)
  python src\\run_intake.py "other_file.xlsx"
  python src\\run_intake.py --show          (just print what is in the database)
"""
import sys

from intake_reader import read_orders, IntakeError
from validator import validate_orders, print_report
import oms_db


def main():
    args = sys.argv[1:]
    conn = oms_db.connect()

    if args and args[0] == "--show":
        oms_db.show_all(conn)
        return 0

    file_path = args[0] if args else "sample_orders/order_intake.xlsx"
    try:
        orders = read_orders(file_path)
    except IntakeError as err:
        print(f"ERROR: {err}")
        return 1

    print(f"Reading {file_path}\n")
    valid, errors = validate_orders(orders)
    print_report(len(orders), valid, errors)

    print("\nSaving valid orders to the database:")
    saved = 0
    for order in valid:
        ok, message = oms_db.add_order(conn, order, source_file=file_path)
        print(f"  {'SAVED  ' if ok else 'REFUSED'} {message}")
        saved += ok
    print(f"\nDone: {saved} saved, {len(orders) - saved} not saved.")
    return 0 if saved == len(orders) else 1


if __name__ == "__main__":
    sys.exit(main())
