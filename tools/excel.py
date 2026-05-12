import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment
from datetime import date

OUTPUT_PATH = "/tmp/route_today.xlsx"
AREA_ORDER = ["EAST", "WEST", "CENTRAL", "SOUTH"]

DRIVER_NAMES = {"A": "Arif", "K": "Kristina"}
DRIVER_COLORS = {"A": "1F4E79", "K": "375623"}


def build_excel(stops: list) -> str:
    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    for driver_key, driver_name in DRIVER_NAMES.items():
        driver_stops = [s for s in stops if s.get("driver", "A") == driver_key]
        ws = wb.create_sheet(title=driver_name)
        _write_sheet(ws, driver_stops, driver_name, driver_key)

    wb.save(OUTPUT_PATH)
    return OUTPUT_PATH


def _write_sheet(ws, stops: list, driver_name: str, driver_key: str):
    ws.column_dimensions["A"].width = 42
    ws.column_dimensions["B"].width = 12
    ws.column_dimensions["C"].width = 12

    color = DRIVER_COLORS[driver_key]
    row = 1

    # Title
    title_cell = ws.cell(row=row, column=1,
                         value=f"{driver_name}'s Route — {date.today().strftime('%B %d, %Y')}")
    title_cell.font = Font(bold=True, size=13)
    row += 2

    # Column headers
    for col, label in [(1, "ADDRESS"), (2, "TYPE"), (3, "# PACKAGES")]:
        cell = ws.cell(row=row, column=col, value=label)
        cell.font = Font(bold=True, size=10)
        cell.alignment = Alignment(horizontal="center" if col > 1 else "left")
    row += 1

    # Group by area
    by_area: dict = {}
    for stop in stops:
        area = stop.get("area", "CENTRAL")
        by_area.setdefault(area, []).append(stop)

    for area in AREA_ORDER:
        area_stops = by_area.get(area)
        if not area_stops:
            continue

        # Area header row spans all 3 columns
        for col in range(1, 4):
            cell = ws.cell(row=row, column=col)
            cell.fill = PatternFill("solid", fgColor=color)
        header = ws.cell(row=row, column=1, value=area)
        header.font = Font(bold=True, size=11, color="FFFFFF")
        header.alignment = Alignment(horizontal="left")
        row += 1

        for stop in area_stops:
            pkg = stop.get("packages", 1)
            stop_type = stop.get("type", "drop")

            ws.cell(row=row, column=1, value=stop.get("address", ""))
            ws.cell(row=row, column=2, value=stop_type)
            if stop_type != "pick":
                ws.cell(row=row, column=3, value=pkg).alignment = Alignment(horizontal="center")
            row += 1

        row += 1
