"""Creates sample_orders/order_intake.xlsx (the intake template).
One tab, one row per order. Media types 1-3 sit side by side."""
from pathlib import Path
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.utils import get_column_letter

HEADERS = [
    "Order ID", "Advertiser Name", "DSP Platform", "Flight Start", "Flight End",
    "Total Impressions", "CPM (USD)", "Frequency Cap Per Day",
    "Audience Targeting", "Geo Targeting",
    "Media 1 Type", "Media 1 Product", "Media 1 %",
    "Media 2 Type", "Media 2 Product", "Media 2 %",
    "Media 3 Type", "Media 3 Product", "Media 3 %",
]

EXAMPLE = [
    "1001", "Nova Fitness", "Yahoo DSP", "2027-01-01", "2027-01-31",
    3000000, 4.00, 5, "Fitness enthusiasts", "India",
    "Video", "OpenExchange", None,
    "Display", "OpenExchange", None,
    "Native", "Standard", None,
]

def build(path):
    wb = Workbook()
    ws = wb.active
    ws.title = "Orders"
    ws.append(HEADERS)
    ws.append(EXAMPLE)

    head_fill = PatternFill("solid", fgColor="1F3864")
    for c in ws[1]:
        c.font = Font(name="Arial", bold=True, color="FFFFFF")
        c.fill = head_fill
        c.alignment = Alignment(wrap_text=True, vertical="center")
    for row in ws.iter_rows(min_row=2, max_row=200):
        for c in row:
            c.font = Font(name="Arial")
            c.fill = PatternFill("solid", fgColor="FFF2CC")

    for col in (4, 5):  # dates
        for r in range(2, 201):
            ws.cell(r, col).number_format = "yyyy-mm-dd"
    for col in (13, 16, 19):  # % columns
        for r in range(2, 201):
            ws.cell(r, col).number_format = "0.0%"
    for r in range(2, 201):
        ws.cell(r, 6).number_format = "#,##0"
        ws.cell(r, 7).number_format = "0.00"

    def dv(formula, cols):
        d = DataValidation(type="list", formula1=formula, allow_blank=True)
        ws.add_data_validation(d)
        for col in cols:
            L = get_column_letter(col)
            d.add(f"{L}2:{L}200")

    dv('"Yahoo DSP,GroundTruth,Other"', [3])
    dv('"Display,Video,Native,Audio"', [11, 14, 17])
    dv('"OpenExchange,Standard"', [12, 15, 18])

    for i in range(1, len(HEADERS) + 1):
        ws.column_dimensions[get_column_letter(i)].width = 18
    ws.row_dimensions[1].height = 32
    ws.freeze_panes = "B2"

    notes = wb.create_sheet("How to fill")
    for line in [
        "One row = one order (one Order ID).",
        "Fill only the yellow cells. Row 2 is an example with made-up data; replace or delete it.",
        "Media 2 and Media 3 can be left empty.",
        "Leave every Media % blank for an equal split, or type all of them (they must total 100%).",
        "Frequency Cap Per Day is a plain number (5 means 5 impressions per person per day).",
        "Dates are written as yyyy-mm-dd, for example 2027-01-31.",
    ]:
        notes.append([line])
    notes.column_dimensions["A"].width = 100

    Path(path).parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)

if __name__ == "__main__":
    build("sample_orders/order_intake.xlsx")
    print("Created sample_orders/order_intake.xlsx")
