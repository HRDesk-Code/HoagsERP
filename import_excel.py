import sqlite3
import openpyxl
import os
import re
from datetime import datetime

DB_PATH   = os.path.join(os.path.dirname(os.path.abspath(__file__)), "erp.db")
XLSX_PATH = "/Users/velun/Downloads/IN House Components.xlsx"

def get_location_id(conn, name):
    row = conn.execute("SELECT id FROM locations WHERE name=?", (name,)).fetchone()
    return row[0] if row else None

def safe_float(val):
    if val is None:
        return 0.0
    if isinstance(val, (int, float)):
        return float(val)
    try:
        return float(str(val).replace(',', '').strip())
    except Exception:
        return 0.0

def eval_formula_qty(val):
    """Evaluate simple Excel formula strings like '=2500+1900' or '=4000*2'."""
    if val is None:
        return 0.0
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip()
    if s.startswith('='):
        expr = s[1:]
        # Only allow digits, +, -, *, /, spaces, ()
        if re.match(r'^[\d\s\+\-\*\/\(\)\.]+$', expr):
            try:
                return float(eval(expr))
            except Exception:
                pass
    try:
        return float(s)
    except Exception:
        return 0.0

def import_raw_material(conn, ws, location_id):
    header_row = None
    for i, row in enumerate(ws.iter_rows(values_only=True), start=1):
        if row[1] == 'Item' and row[2] == 'MPN':
            header_row = i
            break
    if not header_row:
        print("Raw material: header not found")
        return

    count = 0
    for row in ws.iter_rows(min_row=header_row + 1, values_only=True):
        if row[1] is None:
            continue
        mpn         = str(row[2]).strip() if row[2] else ""
        footprint   = str(row[3]).strip() if row[3] else ""
        description = str(row[4]).strip() if row[4] else ""
        qty         = eval_formula_qty(row[5])
        unit_price  = safe_float(row[6])
        remarks     = str(row[9]).strip() if row[9] else ""

        if not mpn:
            continue

        cur = conn.execute(
            "INSERT INTO parts (mpn, description, footprint) VALUES (?,?,?)",
            (mpn, description, footprint)
        )
        part_id = cur.lastrowid

        conn.execute(
            """INSERT INTO inventory (part_id, location_id, quantity, unit_price_usd, remarks)
               VALUES (?,?,?,?,?)""",
            (part_id, location_id, qty, unit_price, remarks)
        )
        count += 1

    print(f"Raw material: imported {count} parts → Hoags Store")

def import_wip(conn, ws, location_id):
    header_row = None
    for i, row in enumerate(ws.iter_rows(values_only=True), start=1):
        if row[1] == 'Item' and row[2] == 'Quantity':
            header_row = i
            break
    if not header_row:
        print("WIP: header not found")
        return

    # Find EMS location
    ems_id = get_location_id(conn, "EMS")

    count = 0
    for row in ws.iter_rows(min_row=header_row + 1, values_only=True):
        if row[1] is None:
            continue
        qty_per_board = safe_float(row[2])
        reference     = str(row[3]).strip() if row[3] else ""
        part_name     = str(row[4]).strip() if row[4] else ""
        footprint     = str(row[5]).strip() if row[5] else ""
        description   = str(row[6]).strip() if row[6] else ""
        make          = str(row[7]).strip() if row[7] else ""
        mpn           = str(row[8]).strip() if row[8] else ""
        sent_qty      = eval_formula_qty(row[9])
        unit_price    = safe_float(row[11])

        if not mpn and not part_name:
            continue

        key = mpn if mpn and mpn != r'\xa0' else part_name
        cur = conn.execute(
            "INSERT INTO parts (mpn, description, footprint, make) VALUES (?,?,?,?)",
            (key, description or part_name, footprint, make)
        )
        part_id = cur.lastrowid

        conn.execute(
            """INSERT INTO inventory (part_id, location_id, quantity, unit_price_usd, remarks)
               VALUES (?,?,?,?,?)""",
            (part_id, ems_id, sent_qty, unit_price, f"WIP at EMS | ref:{reference}")
        )
        count += 1

    print(f"WIP: imported {count} parts → EMS")

def import_switchy(conn, ws, location_id):
    header_row = None
    for i, row in enumerate(ws.iter_rows(values_only=True), start=1):
        if row[1] == 'Sl:No' and row[2] == 'Part No':
            header_row = i
            break
    if not header_row:
        print("Switchy: header not found")
        return

    count = 0
    for row in ws.iter_rows(min_row=header_row + 1, values_only=True):
        if row[1] is None:
            continue
        part_no     = str(row[2]).strip() if row[2] else ""
        value       = str(row[3]).strip() if row[3] else ""
        package     = str(row[4]).strip() if row[4] else ""
        category    = str(row[5]).strip() if row[5] else ""
        qty         = safe_float(row[6])
        unit_price  = safe_float(row[7])
        updated     = row[8]
        remarks     = str(row[11]).strip() if row[11] else ""
        box         = str(row[12]).strip() if row[12] else ""

        if not part_no:
            continue

        description = f"{value} {package} {category}".strip()
        cur = conn.execute(
            "INSERT INTO parts (mpn, part_no, description, footprint, category) VALUES (?,?,?,?,?)",
            (part_no, part_no, description, package, category)
        )
        part_id = cur.lastrowid

        updated_at = updated.strftime("%Y-%m-%d") if isinstance(updated, datetime) else None
        conn.execute(
            """INSERT INTO inventory (part_id, location_id, quantity, unit_price_usd, updated_at, remarks, box)
               VALUES (?,?,?,?,?,?,?)""",
            (part_id, location_id, qty, unit_price,
             updated_at or datetime.now().strftime("%Y-%m-%d"), remarks, box)
        )
        count += 1

    print(f"Switchy: imported {count} parts → Switchy")

def run():
    conn = sqlite3.connect(DB_PATH)
    wb   = openpyxl.load_workbook(XLSX_PATH)

    hoags_id   = get_location_id(conn, "Hoags Store")
    switchy_id = get_location_id(conn, "Switchy")

    import_raw_material(conn, wb['Hoags Raw material'], hoags_id)
    import_wip(conn, wb['WIP'], hoags_id)
    import_switchy(conn, wb['Switchy Materials'], switchy_id)

    conn.commit()
    conn.close()

    # Summary
    conn2 = sqlite3.connect(DB_PATH)
    rows = conn2.execute("""
        SELECT l.name, COUNT(i.id), SUM(i.quantity)
        FROM inventory i JOIN locations l ON i.location_id=l.id
        GROUP BY l.name
    """).fetchall()
    print("\n=== Import Summary ===")
    for loc, cnt, qty in rows:
        print(f"  {loc:20s} : {cnt:3d} parts, {int(qty or 0):,} total units")
    conn2.close()

if __name__ == "__main__":
    run()
