import sqlite3
import os
import csv
import io
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from flask import (Blueprint, render_template, request, redirect,
                   url_for, flash, session, jsonify, g)
import openpyxl

bom_bp = Blueprint('bom', __name__)

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "erp.db")

# Load .env
_env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".env")
if os.path.exists(_env_path):
    with open(_env_path) as _f:
        for _line in _f:
            _line = _line.strip()
            if _line and not _line.startswith("#") and "=" in _line:
                _k, _v = _line.split("=", 1)
                os.environ.setdefault(_k.strip(), _v.strip())

SENDER    = "HRDesk@hoags.in"
SMTP_HOST = "smtp.office365.com"
SMTP_PORT = 587

# Known distributors to quote from
DISTRIBUTORS = [
    {"name": "LCSC",        "email": "sales@lcsc.com"},
    {"name": "Mouser",      "email": "indiasales@mouser.com"},
    {"name": "Electronica", "email": "sales@electronicacomponents.in"},
    {"name": "IN-Fortune",  "email": "info@in-fortune.com"},
]


def get_db():
    if 'db' not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
    return g.db


# ── Projects ──────────────────────────────────────────────────────────────────

@bom_bp.route('/projects')
def projects():
    db   = get_db()
    rows = db.execute("""
        SELECT p.*, COUNT(b.id) as bom_count
        FROM projects p LEFT JOIN boms b ON b.project_id=p.id
        GROUP BY p.id ORDER BY p.name
    """).fetchall()
    return render_template('projects.html', projects=rows)


@bom_bp.route('/projects/new', methods=['GET', 'POST'])
def new_project():
    db = get_db()
    if request.method == 'POST':
        name     = request.form['name'].strip()
        customer = request.form['customer'].strip()
        if not name:
            flash('Project name required.', 'danger')
        else:
            try:
                db.execute("INSERT INTO projects (name, customer) VALUES (?,?)", (name, customer))
                db.commit()
                flash(f'Project "{name}" created.', 'success')
                return redirect(url_for('bom.projects'))
            except sqlite3.IntegrityError:
                flash('Project name already exists.', 'danger')
    return render_template('new_project.html')


# ── BOM Upload ────────────────────────────────────────────────────────────────

@bom_bp.route('/projects/<int:project_id>/bom/upload', methods=['GET', 'POST'])
def upload_bom(project_id):
    db      = get_db()
    project = db.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
    if not project:
        flash('Project not found.', 'danger')
        return redirect(url_for('bom.projects'))

    if request.method == 'POST':
        version = request.form.get('version', 'v1.0').strip()
        f       = request.files.get('bom_file')
        if not f:
            flash('No file uploaded.', 'danger')
            return redirect(request.url)

        filename = f.filename.lower()
        rows     = []

        try:
            if filename.endswith('.xlsx') or filename.endswith('.xls'):
                wb  = openpyxl.load_workbook(f, data_only=True)
                ws  = wb.active
                hdr = None
                for i, row in enumerate(ws.iter_rows(values_only=True)):
                    vals = [str(c).strip() if c is not None else '' for c in row]
                    # Detect header row: look for MPN / Part / Reference
                    if hdr is None:
                        joined = ' '.join(vals).lower()
                        if any(k in joined for k in ['mpn', 'part number', 'part no', 'reference', 'designator']):
                            hdr = [v.lower() for v in vals]
                        continue
                    if hdr:
                        rows.append(dict(zip(hdr, vals)))

            elif filename.endswith('.csv'):
                content = f.read().decode('utf-8', errors='replace')
                reader  = csv.DictReader(io.StringIO(content))
                rows    = [dict(r) for r in reader]
            else:
                flash('Unsupported file format. Upload .xlsx or .csv', 'danger')
                return redirect(request.url)
        except Exception as e:
            flash(f'Error reading file: {e}', 'danger')
            return redirect(request.url)

        if not rows:
            flash('No data found in file.', 'danger')
            return redirect(request.url)

        # Create BOM record
        cur    = db.execute(
            "INSERT INTO boms (project_id, version, status, created_by) VALUES (?,?,?,?)",
            (project_id, version, 'draft', session.get('user_name', 'system'))
        )
        bom_id = cur.lastrowid

        # Parse rows — flexible column mapping
        def find(row, *keys):
            for k in keys:
                for col in row:
                    if k in col.lower():
                        v = row[col].strip()
                        if v:
                            return v
            return ''

        inserted = 0
        for row in rows:
            mpn      = find(row, 'mpn', 'part number', 'part no', 'manufacturer part')
            ref      = find(row, 'reference', 'designator', 'ref des')
            qty_str  = find(row, 'quantity', 'qty', 'count')
            footprint= find(row, 'footprint', 'package', 'pcb')
            desc     = find(row, 'description', 'value', 'desc')

            if not mpn and not ref:
                continue
            try:
                qty = float(qty_str) if qty_str else 1.0
            except ValueError:
                qty = 1.0

            # Try to match to existing part
            part_row = db.execute(
                "SELECT id FROM parts WHERE mpn=? OR part_no=?", (mpn, mpn)
            ).fetchone()
            part_id = part_row['id'] if part_row else None

            db.execute("""
                INSERT INTO bom_items (bom_id, part_id, mpn, reference, quantity, footprint, description)
                VALUES (?,?,?,?,?,?,?)
            """, (bom_id, part_id, mpn, ref, qty, footprint, desc))
            inserted += 1

        db.commit()
        flash(f'BOM "{version}" uploaded with {inserted} line items.', 'success')
        return redirect(url_for('bom.bom_detail', bom_id=bom_id))

    existing_boms = db.execute(
        "SELECT * FROM boms WHERE project_id=? ORDER BY created_at DESC", (project_id,)
    ).fetchall()
    return render_template('upload_bom.html', project=project, existing_boms=existing_boms)


# ── BOM Detail ────────────────────────────────────────────────────────────────

@bom_bp.route('/bom/<int:bom_id>')
def bom_detail(bom_id):
    db  = get_db()
    bom = db.execute("""
        SELECT b.*, p.name as project_name, p.customer
        FROM boms b JOIN projects p ON b.project_id=p.id
        WHERE b.id=?
    """, (bom_id,)).fetchone()
    if not bom:
        flash('BOM not found.', 'danger')
        return redirect(url_for('bom.projects'))

    items = db.execute("""
        SELECT bi.*, p.mpn as matched_mpn, p.description as matched_desc,
               COALESCE(SUM(i.quantity), 0) as in_stock
        FROM bom_items bi
        LEFT JOIN parts p ON bi.part_id=p.id
        LEFT JOIN inventory i ON i.part_id=bi.part_id
        GROUP BY bi.id
        ORDER BY bi.reference
    """, ).fetchall()
    # Filter to this BOM
    items = db.execute("""
        SELECT bi.*, p.mpn as matched_mpn, p.description as matched_desc,
               COALESCE(SUM(i.quantity), 0) as in_stock
        FROM bom_items bi
        LEFT JOIN parts p ON bi.part_id=p.id
        LEFT JOIN inventory i ON i.part_id=bi.part_id
        WHERE bi.bom_id=?
        GROUP BY bi.id
        ORDER BY bi.reference
    """, (bom_id,)).fetchall()

    return render_template('bom_detail.html', bom=bom, items=items)


# ── Kitting List (landing page) ───────────────────────────────────────────────

@bom_bp.route('/kitting')
def kitting_list():
    if 'user_id' not in session:
        return redirect(url_for('login'))
    db   = get_db()
    boms = db.execute("""
        SELECT b.id, b.version, b.status, b.created_at, b.created_by,
               p.name as project_name, p.customer,
               COUNT(bi.id) as item_count
        FROM boms b
        JOIN projects p ON b.project_id=p.id
        LEFT JOIN bom_items bi ON bi.bom_id=b.id
        GROUP BY b.id
        ORDER BY p.name, b.version DESC
    """).fetchall()
    return render_template('kitting_list.html', boms=boms)


# ── Kitting Check ─────────────────────────────────────────────────────────────

@bom_bp.route('/bom/<int:bom_id>/kit', methods=['GET', 'POST'])
def kitting_check(bom_id):
    db  = get_db()
    bom = db.execute("""
        SELECT b.*, p.name as project_name, p.customer
        FROM boms b JOIN projects p ON b.project_id=p.id
        WHERE b.id=?
    """, (bom_id,)).fetchone()

    result = None
    kit_qty = 0

    if request.method == 'POST':
        kit_qty = int(request.form.get('kit_qty', 1))

        items = db.execute("""
            SELECT bi.mpn, bi.reference, bi.quantity, bi.description, bi.footprint,
                   bi.part_id, COALESCE(SUM(i.quantity), 0) as in_stock
            FROM bom_items bi
            LEFT JOIN inventory i ON i.part_id=bi.part_id
            WHERE bi.bom_id=?
            GROUP BY bi.id
        """, (bom_id,)).fetchall()

        available   = []
        shortage    = []
        unmatched   = []

        for item in items:
            needed = item['quantity'] * kit_qty
            stock  = item['in_stock']

            if item['part_id'] is None:
                unmatched.append({
                    'mpn': item['mpn'], 'ref': item['reference'],
                    'needed': needed, 'stock': 0, 'shortage': needed,
                    'desc': item['description']
                })
            elif stock >= needed:
                available.append({
                    'mpn': item['mpn'], 'ref': item['reference'],
                    'needed': needed, 'stock': stock,
                    'surplus': stock - needed, 'desc': item['description']
                })
            else:
                shortage.append({
                    'mpn': item['mpn'], 'ref': item['reference'],
                    'needed': needed, 'stock': stock,
                    'shortage': needed - stock, 'desc': item['description']
                })

        result = {
            'kit_qty':   kit_qty,
            'available': available,
            'shortage':  shortage,
            'unmatched': unmatched,
            'can_kit':   len(shortage) == 0 and len(unmatched) == 0,
        }

    return render_template('kitting_check.html', bom=bom, result=result, kit_qty=kit_qty)


# ── Send Sourcing Quote Request ───────────────────────────────────────────────

# ── BOM Review — reviewer / admin only ───────────────────────────────────────

@bom_bp.route('/bom/pending-review')
def pending_review():
    if 'user_id' not in session:
        return redirect(url_for('login'))
    role = session.get('user_role', '')
    if role not in ('reviewer', 'admin'):
        flash('You do not have permission to access BOM Review.', 'danger')
        return redirect(url_for('dashboard'))
    db   = get_db()
    boms = db.execute("""
        SELECT b.*, p.name as project_name, p.customer,
               COUNT(bi.id) as item_count,
               SUM(CASE WHEN bi.part_id IS NULL THEN 1 ELSE 0 END) as unmatched
        FROM boms b
        JOIN projects p ON b.project_id=p.id
        LEFT JOIN bom_items bi ON bi.bom_id=b.id
        WHERE b.status='draft'
        GROUP BY b.id
        ORDER BY b.created_at DESC
    """).fetchall()
    return render_template('pending_review.html', boms=boms)


@bom_bp.route('/bom/<int:bom_id>/review', methods=['POST'])
def review_bom(bom_id):
    if 'user_id' not in session:
        return redirect(url_for('login'))
    role = session.get('user_role', '')
    if role not in ('reviewer', 'admin'):
        flash('Permission denied.', 'danger')
        return redirect(url_for('dashboard'))
    db      = get_db()
    action  = request.form.get('action')  # 'approve' or 'reject'
    notes   = request.form.get('review_notes', '').strip()
    new_status = 'approved' if action == 'approve' else 'rejected'
    db.execute("""
        UPDATE boms SET status=?, reviewed_by=?, reviewed_at=CURRENT_TIMESTAMP, review_notes=?
        WHERE id=?
    """, (new_status, session['user_name'], notes, bom_id))
    db.commit()
    flash(f'BOM {new_status}.', 'success' if action == 'approve' else 'warning')
    return redirect(url_for('bom.pending_review'))


# ── Send Sourcing Quote Request ───────────────────────────────────────────────

@bom_bp.route('/bom/<int:bom_id>/source', methods=['POST'])
def send_sourcing_email(bom_id):
    db  = get_db()
    bom = db.execute("""
        SELECT b.*, p.name as project_name
        FROM boms b JOIN projects p ON b.project_id=p.id
        WHERE b.id=?
    """, (bom_id,)).fetchone()

    kit_qty   = int(request.form.get('kit_qty', 1))
    shortage  = request.form.getlist('shortage_mpn')
    shortage_qty = request.form.getlist('shortage_qty')
    shortage_desc = request.form.getlist('shortage_desc')

    if not shortage:
        flash('No shortage items to source.', 'warning')
        return redirect(url_for('bom.kitting_check', bom_id=bom_id))

    # Build BOM table for email
    bom_table = ""
    for mpn, qty, desc in zip(shortage, shortage_qty, shortage_desc):
        bom_table += f"  {mpn:<30} Qty: {qty:<8} {desc}\n"

    password = os.environ.get("EMAIL_PASSWORD")
    sent_to  = []

    for dist in DISTRIBUTORS:
        body = f"""\
Dear {dist['name']} Team,

We are Hoags Technologies India Pvt. Ltd. — an electronics product company based in India.

We require a quotation and availability for the following components for our project \
"{bom['project_name']}" (Kitting Qty: {kit_qty} units):

{'='*60}
{'MPN':<30} {'Required Qty':<15} Description
{'='*60}
{bom_table}{'='*60}

Please provide:
  1. Unit price (INR or USD)
  2. Available stock / lead time
  3. MOQ
  4. Any alternative part suggestions

Kindly revert at the earliest to: sourcing@hoags.in

Regards,
Sourcing Team
Hoags Technologies India Pvt. Ltd.
"""
        try:
            msg = MIMEMultipart()
            msg["Subject"] = f"RFQ — Components Required for {bom['project_name']} ({kit_qty} units)"
            msg["From"]    = SENDER
            msg["To"]      = dist['email']
            msg.attach(MIMEText(body, "plain"))

            with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as server:
                server.ehlo(); server.starttls()
                server.login(SENDER, password)
                server.sendmail(SENDER, dist['email'], msg.as_string())
            sent_to.append(dist['name'])
        except Exception as e:
            flash(f"Failed to email {dist['name']}: {e}", 'warning')

    if sent_to:
        flash(f"RFQ sent to: {', '.join(sent_to)}", 'success')

    return redirect(url_for('bom.kitting_check', bom_id=bom_id))
