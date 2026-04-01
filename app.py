import sqlite3, os, hashlib, io
import qrcode
from functools import wraps
from flask import (Flask, render_template, request, redirect, url_for,
                   session, flash, g, send_file, jsonify)

app = Flask(__name__)
app.secret_key = "hoags-erp-secret-2026"
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "erp.db")

from bom import bom_bp
app.register_blueprint(bom_bp)

# ── Role hierarchy ─────────────────────────────────────────────────────────────
ROLE_LEVEL  = {'viewer': 1, 'user': 2, 'reviewer': 3, 'manager': 4, 'admin': 5}
ROLE_LABELS = {
    'viewer':   ('View Only',        'secondary'),
    'user':     ('Store / Sourcing', 'primary'),
    'reviewer': ('Reviewer',         'warning'),
    'manager':  ('Manager',          'info'),
    'admin':    ('Admin',            'danger'),
}

# ── DB helpers ─────────────────────────────────────────────────────────────────
def get_db():
    if 'db' not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
    return g.db

@app.teardown_appcontext
def close_db(e=None):
    db = g.pop('db', None)
    if db: db.close()

def hash_pw(pw):
    return hashlib.sha256(pw.encode()).hexdigest()

# Category prefix map for Hoags Part Numbers (HPN)
_HPN_PREFIXES = {
    'resistor':   'R', 'res': 'R',
    'capacitor':  'C', 'cap': 'C',
    'inductor':   'L', 'ind': 'L',
    'ic':         'U', 'integrated': 'U',
    'diode':      'D', 'led': 'D',
    'transistor': 'Q', 'mosfet': 'Q', 'bjt': 'Q',
    'connector':  'J', 'conn': 'J',
    'module':     'M', 'mod': 'M',
    'power':      'P', 'regulator': 'P',
    'crystal':    'X', 'oscillator': 'X',
    'fuse':       'F',
    'relay':      'K',
    'switch':     'S',
    'transformer':'T',
}

def generate_hoags_pn(db, category=''):
    """Generate next Hoags Part Number: HPN[X][000001] — 10 chars total."""
    cat = (category or '').lower().strip()
    prefix = 'G'  # General
    for key, val in _HPN_PREFIXES.items():
        if key in cat:
            prefix = val
            break
    # Count existing HPNs with this prefix
    count = db.execute(
        "SELECT COUNT(*) FROM parts WHERE hoags_pn LIKE ?", (f"HPN{prefix}%",)
    ).fetchone()[0]
    seq = str(count + 1).zfill(6)
    return f"HPN{prefix}{seq}"

# ── Auth decorators ────────────────────────────────────────────────────────────
def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if 'user_id' not in session:
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated

def role_required(*roles):
    def decorator(f):
        @wraps(f)
        def decorated(*args, **kwargs):
            if 'user_id' not in session:
                return redirect(url_for('login'))
            if session.get('user_role') not in roles:
                flash('You do not have permission to perform this action.', 'danger')
                return redirect(url_for('dashboard'))
            return f(*args, **kwargs)
        return decorated
    return decorator

def min_role(role):
    def decorator(f):
        @wraps(f)
        def decorated(*args, **kwargs):
            if 'user_id' not in session:
                return redirect(url_for('login'))
            if ROLE_LEVEL.get(session.get('user_role'), 0) < ROLE_LEVEL.get(role, 99):
                flash('You do not have permission to perform this action.', 'danger')
                return redirect(url_for('dashboard'))
            return f(*args, **kwargs)
        return decorated
    return decorator

@app.context_processor
def inject_role_info():
    role = session.get('user_role', '')
    return dict(
        user_role=role,
        role_level=ROLE_LEVEL.get(role, 0),
        is_admin=role == 'admin',
        is_manager=role in ('manager', 'admin'),
        is_reviewer=role in ('reviewer', 'admin'),
        is_user=role in ('user', 'admin'),
        can_edit=role in ('user', 'admin'),
        can_review=role in ('reviewer', 'admin'),
    )

# ── Auth ───────────────────────────────────────────────────────────────────────
@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        email = request.form['email'].strip()
        pw    = hash_pw(request.form['password'])
        user  = get_db().execute(
            "SELECT * FROM users WHERE email=? AND password_hash=? AND active=1",
            (email, pw)
        ).fetchone()
        if user:
            session['user_id']   = user['id']
            session['user_name'] = user['name']
            session['user_role'] = user['role']
            return redirect(url_for('dashboard'))
        flash('Invalid email or password.', 'danger')
    return render_template('login.html')

@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))

# ── Dashboard ──────────────────────────────────────────────────────────────────
@app.route('/')
@login_required
def dashboard():
    db = get_db()
    stock = db.execute("""
        SELECT l.name, COUNT(i.id) as parts, SUM(i.quantity) as units,
               SUM(i.quantity * i.unit_price_usd * 84) as value_inr
        FROM inventory i JOIN locations l ON i.location_id=l.id
        GROUP BY l.name ORDER BY l.name
    """).fetchall()
    low = db.execute("""
        SELECT p.mpn, p.description, i.quantity, l.name as location
        FROM inventory i
        JOIN parts p ON i.part_id=p.id
        JOIN locations l ON i.location_id=l.id
        WHERE i.quantity < 100 AND i.quantity > 0
        ORDER BY i.quantity ASC LIMIT 10
    """).fetchall()
    txns = db.execute("""
        SELECT t.type, t.quantity, t.created_at, t.notes,
               p.mpn, fl.name as from_loc, tl.name as to_loc
        FROM transactions t
        JOIN parts p ON t.part_id=p.id
        LEFT JOIN locations fl ON t.from_location_id=fl.id
        LEFT JOIN locations tl ON t.to_location_id=tl.id
        ORDER BY t.created_at DESC LIMIT 10
    """).fetchall()
    total_parts  = db.execute("SELECT COUNT(*) FROM parts").fetchone()[0]
    total_value  = db.execute("SELECT SUM(quantity * unit_price_usd * 84) FROM inventory").fetchone()[0] or 0
    pending_boms = db.execute("SELECT COUNT(*) FROM boms WHERE status='draft'").fetchone()[0]
    return render_template('dashboard.html',
        stock=stock, low=low, txns=txns,
        total_parts=total_parts, total_value=total_value,
        pending_boms=pending_boms)

# ── Parts (all roles can view) ─────────────────────────────────────────────────
@app.route('/parts')
@login_required
def parts():
    db  = get_db()
    q   = request.args.get('q', '').strip()
    loc = request.args.get('loc', '').strip()
    query = """
        SELECT p.id, p.mpn, p.part_no, p.hoags_pn, p.description, p.footprint, p.category, p.make,
               SUM(i.quantity) as total_qty,
               GROUP_CONCAT(l.name || ':' || CAST(i.quantity AS INT), ' | ') as locations
        FROM parts p
        LEFT JOIN inventory i ON i.part_id=p.id
        LEFT JOIN locations l ON i.location_id=l.id
    """
    params, where = [], []
    if q:
        where.append("(p.mpn LIKE ? OR p.description LIKE ? OR p.part_no LIKE ?)")
        params += [f"%{q}%", f"%{q}%", f"%{q}%"]
    if loc:
        where.append("l.name=?")
        params.append(loc)
    if where:
        query += " WHERE " + " AND ".join(where)
    query += " GROUP BY p.id ORDER BY p.mpn"
    parts_list = db.execute(query, params).fetchall()
    locations  = db.execute("SELECT * FROM locations").fetchall()
    return render_template('parts.html', parts=parts_list, locations=locations, q=q, loc=loc)

@app.route('/parts/<int:part_id>')
@login_required
def part_detail(part_id):
    db   = get_db()
    part = db.execute("SELECT * FROM parts WHERE id=?", (part_id,)).fetchone()
    if not part:
        flash('Part not found.', 'danger')
        return redirect(url_for('parts'))
    # Auto-assign Hoags PN if not set
    if not part['hoags_pn']:
        hpn = generate_hoags_pn(db, part['category'] or '')
        db.execute("UPDATE parts SET hoags_pn=? WHERE id=?", (hpn, part_id))
        db.commit()
        part = db.execute("SELECT * FROM parts WHERE id=?", (part_id,)).fetchone()
    inv  = db.execute("""
        SELECT i.*, l.name as location FROM inventory i
        JOIN locations l ON i.location_id=l.id WHERE i.part_id=?
    """, (part_id,)).fetchall()
    txns = db.execute("""
        SELECT t.*, fl.name as from_loc, tl.name as to_loc
        FROM transactions t
        LEFT JOIN locations fl ON t.from_location_id=fl.id
        LEFT JOIN locations tl ON t.to_location_id=tl.id
        WHERE t.part_id=? ORDER BY t.created_at DESC
    """, (part_id,)).fetchall()
    price_history = db.execute("""
        SELECT * FROM part_price_history WHERE part_id=? ORDER BY created_at DESC
    """, (part_id,)).fetchall()
    return render_template('part_detail.html', part=part, inv=inv, txns=txns,
                           price_history=price_history)

# ── Stock In — user / admin only ───────────────────────────────────────────────
@app.route('/stock/in', methods=['GET', 'POST'])
@role_required('user', 'admin')
def stock_in():
    db = get_db()
    # QR pre-fill support
    prefill_part_id = request.args.get('part_id', '')
    if request.method == 'POST':
        part_id   = request.form.get('part_id')
        loc_id    = request.form.get('location_id')
        qty       = float(request.form.get('quantity', 0))
        price     = float(request.form.get('unit_price', 0))
        reference = request.form.get('reference', '')
        notes     = request.form.get('notes', '')
        existing  = db.execute(
            "SELECT id FROM inventory WHERE part_id=? AND location_id=?", (part_id, loc_id)
        ).fetchone()
        if existing:
            db.execute(
                "UPDATE inventory SET quantity=quantity+?, unit_price_usd=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                (qty, price, existing['id'])
            )
        else:
            db.execute(
                "INSERT INTO inventory (part_id, location_id, quantity, unit_price_usd) VALUES (?,?,?,?)",
                (part_id, loc_id, qty, price)
            )
        db.execute("""
            INSERT INTO transactions (part_id, type, quantity, to_location_id, unit_price_usd, reference, notes, created_by)
            VALUES (?,?,?,?,?,?,?,?)
        """, (part_id, 'IN', qty, loc_id, price, reference, notes, session['user_name']))
        # Record price history
        if price and float(price) > 0:
            db.execute("""
                INSERT INTO part_price_history (part_id, unit_price_usd, supplier, reference, created_by)
                VALUES (?,?,?,?,?)
            """, (part_id, price, request.form.get('supplier', ''), reference, session['user_name']))
        db.commit()
        flash('Stock IN recorded.', 'success')
        return redirect(url_for('stock_in'))
    parts_list = db.execute("SELECT id, mpn, description FROM parts ORDER BY mpn").fetchall()
    locations  = db.execute("SELECT * FROM locations").fetchall()
    return render_template('stock_in.html', parts=parts_list, locations=locations,
                           prefill_part_id=prefill_part_id)

# ── Stock Out — user / admin only ─────────────────────────────────────────────
@app.route('/stock/out', methods=['GET', 'POST'])
@role_required('user', 'admin')
def stock_out():
    db = get_db()
    prefill_part_id = request.args.get('part_id', '')
    if request.method == 'POST':
        part_id   = request.form.get('part_id')
        loc_id    = request.form.get('location_id')
        qty       = float(request.form.get('quantity', 0))
        reference = request.form.get('reference', '')
        notes     = request.form.get('notes', '')
        inv = db.execute(
            "SELECT id, quantity FROM inventory WHERE part_id=? AND location_id=?", (part_id, loc_id)
        ).fetchone()
        if not inv or inv['quantity'] < qty:
            flash('Insufficient stock at selected location.', 'danger')
        else:
            db.execute(
                "UPDATE inventory SET quantity=quantity-?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                (qty, inv['id'])
            )
            db.execute("""
                INSERT INTO transactions (part_id, type, quantity, from_location_id, reference, notes, created_by)
                VALUES (?,?,?,?,?,?,?)
            """, (part_id, 'OUT', qty, loc_id, reference, notes, session['user_name']))
            db.commit()
            flash('Stock OUT recorded.', 'success')
        return redirect(url_for('stock_out'))
    parts_list = db.execute("SELECT id, mpn, description FROM parts ORDER BY mpn").fetchall()
    locations  = db.execute("SELECT * FROM locations").fetchall()
    return render_template('stock_out.html', parts=parts_list, locations=locations,
                           prefill_part_id=prefill_part_id)

# ── Transfer — user / admin only ──────────────────────────────────────────────
@app.route('/stock/transfer', methods=['GET', 'POST'])
@role_required('user', 'admin')
def transfer():
    db = get_db()
    if request.method == 'POST':
        part_id  = request.form.get('part_id')
        from_loc = request.form.get('from_location_id')
        to_loc   = request.form.get('to_location_id')
        qty      = float(request.form.get('quantity', 0))
        ref      = request.form.get('reference', '')
        notes    = request.form.get('notes', '')
        inv = db.execute(
            "SELECT id, quantity FROM inventory WHERE part_id=? AND location_id=?", (part_id, from_loc)
        ).fetchone()
        if not inv or inv['quantity'] < qty:
            flash('Insufficient stock at source location.', 'danger')
        else:
            db.execute("UPDATE inventory SET quantity=quantity-?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                       (qty, inv['id']))
            existing = db.execute(
                "SELECT id FROM inventory WHERE part_id=? AND location_id=?", (part_id, to_loc)
            ).fetchone()
            if existing:
                db.execute("UPDATE inventory SET quantity=quantity+?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                           (qty, existing['id']))
            else:
                db.execute("INSERT INTO inventory (part_id, location_id, quantity) VALUES (?,?,?)",
                           (part_id, to_loc, qty))
            db.execute("""
                INSERT INTO transactions (part_id, type, quantity, from_location_id, to_location_id, reference, notes, created_by)
                VALUES (?,?,?,?,?,?,?,?)
            """, (part_id, 'TRANSFER', qty, from_loc, to_loc, ref, notes, session['user_name']))
            db.commit()
            flash('Transfer recorded.', 'success')
        return redirect(url_for('transfer'))
    parts_list = db.execute("SELECT id, mpn, description FROM parts ORDER BY mpn").fetchall()
    locations  = db.execute("SELECT * FROM locations").fetchall()
    return render_template('transfer.html', parts=parts_list, locations=locations)

# ── QR Scan landing — user / admin only ───────────────────────────────────────
@app.route('/scan')
@role_required('user', 'admin')
def scan():
    """Mobile QR scan landing — redirects to stock_in or stock_out based on action param."""
    return render_template('scan.html')

@app.route('/api/scan_part')
@login_required
def api_scan_part():
    """Return part info for a scanned QR code (HOAGS|PART_ID:N|MPN:xxx)."""
    raw = request.args.get('data', '')
    part_id = None
    if 'PART_ID:' in raw:
        try:
            part_id = int(raw.split('PART_ID:')[1].split('|')[0])
        except Exception:
            pass
    if not part_id:
        return jsonify({'error': 'Invalid QR code'}), 400
    db   = get_db()
    part = db.execute("""
        SELECT p.id, p.mpn, p.description, p.footprint, p.category,
               COALESCE(SUM(i.quantity),0) as total_stock
        FROM parts p LEFT JOIN inventory i ON i.part_id=p.id
        WHERE p.id=? GROUP BY p.id
    """, (part_id,)).fetchone()
    if not part:
        return jsonify({'error': 'Part not found'}), 404
    stock = db.execute("""
        SELECT l.name, i.quantity FROM inventory i
        JOIN locations l ON i.location_id=l.id WHERE i.part_id=?
    """, (part_id,)).fetchall()
    return jsonify({
        'id': part['id'], 'mpn': part['mpn'],
        'description': part['description'],
        'total_stock': part['total_stock'],
        'stock_by_location': [{'location': r['name'], 'qty': r['quantity']} for r in stock]
    })

# ── Contacts — user/reviewer/admin ────────────────────────────────────────────
@app.route('/contacts')
@min_role('user')
def contacts():
    db    = get_db()
    ctype = request.args.get('type', '')
    q     = request.args.get('q', '').strip()
    query = "SELECT * FROM contacts"
    params, where = [], []
    if ctype:
        where.append("type=?"); params.append(ctype)
    if q:
        where.append("(name LIKE ? OR company LIKE ? OR email LIKE ?)")
        params += [f"%{q}%", f"%{q}%", f"%{q}%"]
    if where:
        query += " WHERE " + " AND ".join(where)
    query += " ORDER BY type, name"
    rows = db.execute(query, params).fetchall()
    return render_template('contacts.html', contacts=rows, ctype=ctype, q=q)

@app.route('/contacts/add', methods=['GET', 'POST'])
@role_required('user', 'admin')
def add_contact():
    if request.method == 'POST':
        db = get_db()
        db.execute("""INSERT INTO contacts (type, name, company, email, phone, website, notes, created_by)
                      VALUES (?,?,?,?,?,?,?,?)""", (
            request.form['type'], request.form['name'],
            request.form.get('company', ''), request.form.get('email', ''),
            request.form.get('phone', ''), request.form.get('website', ''),
            request.form.get('notes', ''), session['user_name']
        ))
        db.commit()
        flash(f"Contact '{request.form['name']}' added.", 'success')
        return redirect(url_for('contacts'))
    return render_template('add_contact.html')

@app.route('/contacts/<int:contact_id>/delete', methods=['POST'])
@role_required('admin')
def delete_contact(contact_id):
    db = get_db()
    db.execute("DELETE FROM contacts WHERE id=?", (contact_id,))
    db.commit()
    flash('Contact deleted.', 'success')
    return redirect(url_for('contacts'))

# ── User Management — admin only ──────────────────────────────────────────────
@app.route('/users')
@role_required('admin')
def users():
    rows = get_db().execute("SELECT * FROM users ORDER BY role, name").fetchall()
    return render_template('users.html', users=rows, role_labels=ROLE_LABELS)

@app.route('/users/new', methods=['GET', 'POST'])
@role_required('admin')
def new_user():
    if request.method == 'POST':
        name  = request.form['name'].strip()
        email = request.form['email'].strip()
        role  = request.form['role']
        pw    = request.form['password']
        if not name or not email or not pw:
            flash('Name, email and password are required.', 'danger')
        elif role not in ROLE_LEVEL:
            flash('Invalid role.', 'danger')
        else:
            try:
                db = get_db()
                db.execute(
                    "INSERT INTO users (name, email, role, password_hash) VALUES (?,?,?,?)",
                    (name, email, role, hash_pw(pw))
                )
                db.commit()
                flash(f'User "{name}" created with role {role}.', 'success')
                return redirect(url_for('users'))
            except sqlite3.IntegrityError:
                flash('Email already exists.', 'danger')
    return render_template('new_user.html', roles=ROLE_LEVEL)

@app.route('/users/<int:user_id>/toggle', methods=['POST'])
@role_required('admin')
def toggle_user(user_id):
    db   = get_db()
    user = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    if user['id'] == session['user_id']:
        flash('Cannot deactivate yourself.', 'danger')
    else:
        new_status = 0 if user['active'] else 1
        db.execute("UPDATE users SET active=? WHERE id=?", (new_status, user_id))
        db.commit()
        flash(f"User {'activated' if new_status else 'deactivated'}.", 'success')
    return redirect(url_for('users'))

@app.route('/users/<int:user_id>/role', methods=['POST'])
@role_required('admin')
def change_role(user_id):
    new_role = request.form.get('role')
    if new_role not in ROLE_LEVEL:
        flash('Invalid role.', 'danger')
    elif user_id == session['user_id']:
        flash('Cannot change your own role.', 'danger')
    else:
        db = get_db()
        db.execute("UPDATE users SET role=? WHERE id=?", (new_role, user_id))
        db.commit()
        flash('Role updated.', 'success')
    return redirect(url_for('users'))

@app.route('/users/<int:user_id>/reset_password', methods=['POST'])
@role_required('admin')
def reset_password(user_id):
    new_pw = request.form.get('new_password', '').strip()
    if len(new_pw) < 6:
        flash('Password must be at least 6 characters.', 'danger')
    else:
        db = get_db()
        db.execute("UPDATE users SET password_hash=? WHERE id=?", (hash_pw(new_pw), user_id))
        db.commit()
        flash('Password reset successfully.', 'success')
    return redirect(url_for('users'))

# ── QR Code image ──────────────────────────────────────────────────────────────
@app.route('/qr/<int:part_id>')
@login_required
def qr_code(part_id):
    part = get_db().execute("SELECT mpn, description FROM parts WHERE id=?", (part_id,)).fetchone()
    if not part: return "Not found", 404
    data = f"HOAGS|PART_ID:{part_id}|MPN:{part['mpn']}"
    img  = qrcode.make(data)
    buf  = io.BytesIO()
    img.save(buf, format='PNG')
    buf.seek(0)
    return send_file(buf, mimetype='image/png')

@app.route('/qr/scanner')
@login_required
def qr_scanner_link():
    """QR code image that links to the mobile scanner page."""
    url = request.host_url.rstrip('/') + '/scan'
    import qrcode as _qr
    img = _qr.make(url)
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    buf.seek(0)
    return send_file(buf, mimetype='image/png')

# ── API: part stock ────────────────────────────────────────────────────────────
@app.route('/api/part_stock/<int:part_id>')
@login_required
def api_part_stock(part_id):
    rows = get_db().execute("""
        SELECT l.id, l.name, i.quantity
        FROM inventory i JOIN locations l ON i.location_id=l.id
        WHERE i.part_id=?
    """, (part_id,)).fetchall()
    return jsonify([dict(r) for r in rows])

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5050))
    debug = os.environ.get('FLASK_ENV') != 'production'
    app.run(debug=debug, host='0.0.0.0', port=port)
