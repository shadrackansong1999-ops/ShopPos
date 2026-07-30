"""
ShopPOS Cloud Relay API
=======================
Deploy this on any cloud host (Render, Railway, Fly.io, DigitalOcean).
Receives pushed events from ShopPOS desktop sync agents,
serves them to the remote web dashboard.

Environment variables required:
  SECRET_KEY      Random secret for JWT signing
  DATABASE_URL    PostgreSQL connection string (or leave blank for SQLite dev)
  PORT            (optional, default 8000)

Tables:
  shops           Registered shops (name, key_hash, owner credentials)
  sales_events    Sale records pushed from desktop
  stock_events    Stock movement records
  snapshots       Daily summary snapshots
  alerts          Low-stock and other alerts
"""

import os
import sys
import json
import hashlib
import secrets
import logging
from datetime import datetime, date, timedelta
from functools import wraps

from flask import Flask, request, jsonify, g
from flask_cors import CORS

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("relay")

app = Flask(__name__)
CORS(app, origins="*")

SECRET_KEY   = os.environ.get("SECRET_KEY", secrets.token_hex(32))
DATABASE_URL = os.environ.get("DATABASE_URL", "")
DEV_MODE     = not DATABASE_URL   # use SQLite if no Postgres URL

# ── Database bootstrap ─────────────────────────────────────────────────────────
def get_db():
    if "db" not in g:
        if DEV_MODE:
            import sqlite3
            os.makedirs("relay_data", exist_ok=True)
            conn = sqlite3.connect("relay_data/relay.db", timeout=10)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            g.db = conn
        else:
            import psycopg2
            import psycopg2.extras
            conn = psycopg2.connect(DATABASE_URL)
            conn.autocommit = False
            g.db = conn
    return g.db

@app.teardown_appcontext
def close_db(e=None):
    db = g.pop("db", None)
    if db:
        try:
            db.close()
        except Exception:
            pass

def init_db():
    """Create all tables on startup."""
    db = get_db()
    c  = db.cursor()

    c.execute("""CREATE TABLE IF NOT EXISTS shops (
        id          TEXT PRIMARY KEY,
        name        TEXT NOT NULL,
        key_hash    TEXT NOT NULL,
        owner_email TEXT NOT NULL UNIQUE,
        owner_pw    TEXT NOT NULL,
        created_at  TEXT DEFAULT (datetime('now')),
        last_seen   TEXT
    )""")

    c.execute("""CREATE TABLE IF NOT EXISTS sales_events (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        shop_id       TEXT NOT NULL,
        local_id      INTEGER NOT NULL,
        invoice       TEXT NOT NULL,
        customer_name TEXT,
        cashier       TEXT,
        subtotal      REAL,
        discount      REAL,
        total         REAL,
        amount_paid   REAL,
        change_given  REAL,
        payment_method TEXT,
        status        TEXT,
        notes         TEXT,
        items_json    TEXT,
        local_ts      TEXT,
        received_at   TEXT DEFAULT (datetime('now')),
        UNIQUE(shop_id, local_id)
    )""")

    c.execute("""CREATE TABLE IF NOT EXISTS stock_events (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        shop_id       TEXT NOT NULL,
        local_id      INTEGER NOT NULL,
        product_name  TEXT,
        movement_type TEXT,
        quantity      INTEGER,
        reference     TEXT,
        notes         TEXT,
        local_ts      TEXT,
        received_at   TEXT DEFAULT (datetime('now')),
        UNIQUE(shop_id, local_id)
    )""")

    c.execute("""CREATE TABLE IF NOT EXISTS snapshots (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        shop_id         TEXT NOT NULL,
        snap_date       TEXT NOT NULL,
        total_revenue   REAL,
        num_sales       INTEGER,
        total_discounts REAL,
        by_payment_json TEXT,
        by_cashier_json TEXT,
        low_stock_count INTEGER,
        received_at     TEXT DEFAULT (datetime('now')),
        UNIQUE(shop_id, snap_date)
    )""")

    c.execute("""CREATE TABLE IF NOT EXISTS alerts (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        shop_id      TEXT NOT NULL,
        alert_type   TEXT NOT NULL,
        payload_json TEXT,
        is_read      INTEGER DEFAULT 0,
        created_at   TEXT DEFAULT (datetime('now'))
    )""")

    # Owner JWT sessions (simple token store)
    c.execute("""CREATE TABLE IF NOT EXISTS sessions (
        token      TEXT PRIMARY KEY,
        shop_id    TEXT NOT NULL,
        expires_at TEXT NOT NULL
    )""")

    db.commit()

# ── Auth helpers ───────────────────────────────────────────────────────────────
def _hash(s):
    return hashlib.sha256(s.encode()).hexdigest()

def _new_token(shop_id):
    """Create a 24-hour session token for the owner dashboard."""
    token = secrets.token_hex(32)
    exp   = (datetime.utcnow() + timedelta(hours=24)).isoformat()
    db = get_db()
    db.execute("INSERT OR REPLACE INTO sessions (token,shop_id,expires_at) VALUES (?,?,?)",
               (token, shop_id, exp))
    db.commit()
    return token

def _validate_token(token):
    """Returns shop_id or None."""
    db  = get_db()
    row = db.execute(
        "SELECT shop_id, expires_at FROM sessions WHERE token=?", (token,)
    ).fetchone()
    if not row:
        return None
    if datetime.utcnow().isoformat() > row["expires_at"]:
        db.execute("DELETE FROM sessions WHERE token=?", (token,))
        db.commit()
        return None
    return row["shop_id"]

def _shop_key_ok(shop_id, provided_key):
    db  = get_db()
    row = db.execute("SELECT key_hash FROM shops WHERE id=?", (shop_id,)).fetchone()
    if not row:
        return False
    return row["key_hash"] == _hash(provided_key)

def require_token(f):
    """Decorator: validate Bearer token for dashboard routes."""
    @wraps(f)
    def wrapper(*args, **kwargs):
        auth = request.headers.get("Authorization","")
        token = auth.replace("Bearer ","").strip()
        shop_id = _validate_token(token)
        if not shop_id:
            return jsonify({"ok":False,"error":"Unauthorized"}), 401
        g.shop_id = shop_id
        return f(*args, **kwargs)
    return wrapper

def require_shop_key(f):
    """Decorator: validate X-Shop-Key header for push routes."""
    @wraps(f)
    def wrapper(*args, **kwargs):
        key     = request.headers.get("X-Shop-Key","")
        payload = request.get_json(force=True, silent=True) or {}
        shop_id = payload.get("shop_id","")
        if not shop_id or not _shop_key_ok(shop_id, key):
            return jsonify({"ok":False,"error":"Invalid shop key"}), 401
        g.shop_id = shop_id
        return f(*args, **kwargs)
    return wrapper

def ok(data=None, **kw):
    return jsonify({"ok":True,"data":data,**kw})

def err(msg, code=400):
    return jsonify({"ok":False,"error":str(msg)}), code

# ── Health ─────────────────────────────────────────────────────────────────────
@app.route("/")
@app.route("/health")
def health():
    return ok(message="ShopPOS Cloud Relay running", mode="dev" if DEV_MODE else "prod")

# ── Registration ───────────────────────────────────────────────────────────────
@app.route("/api/register", methods=["POST"])
def register():
    """Called once from ShopPOS desktop during setup."""
    if request.headers.get("X-Shop-Key") != "__register__":
        return err("Bad registration key", 401)
    d = request.get_json(force=True) or {}
    shop_name  = d.get("shop_name","").strip()
    email      = d.get("admin_email","").strip().lower()
    pw_hash    = d.get("admin_password","")
    shop_key   = d.get("shop_key","")

    if not shop_name or not email or not pw_hash or not shop_key:
        return err("Missing fields")

    db = get_db()
    # Check email not taken
    if db.execute("SELECT id FROM shops WHERE owner_email=?", (email,)).fetchone():
        return err("Email already registered")

    shop_id = secrets.token_hex(8)
    db.execute(
        "INSERT INTO shops (id,name,key_hash,owner_email,owner_pw) VALUES (?,?,?,?,?)",
        (shop_id, shop_name, _hash(shop_key), email, pw_hash)
    )
    db.commit()
    log.info(f"Registered shop {shop_id} ({shop_name})")
    return ok(shop_id=shop_id, message=f"Shop '{shop_name}' registered")

# ── Push (desktop → relay) ────────────────────────────────────────────────────
@app.route("/api/push", methods=["POST"])
@require_shop_key
def push():
    """Receive a batch push from a ShopPOS desktop sync agent."""
    d       = request.get_json(force=True) or {}
    shop_id = g.shop_id
    db      = get_db()

    # ── Sales ─────────────────────────────────────────────────────────────────
    for s in d.get("sales", []):
        try:
            db.execute("""INSERT OR IGNORE INTO sales_events
                (shop_id,local_id,invoice,customer_name,cashier,subtotal,discount,
                 total,amount_paid,change_given,payment_method,status,notes,
                 items_json,local_ts)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (shop_id, s["id"], s["invoice_number"], s.get("customer_name"),
                 s.get("cashier"), s.get("subtotal"), s.get("discount"),
                 s.get("total"), s.get("amount_paid"), s.get("change_given"),
                 s.get("payment_method"), s.get("status"), s.get("notes"),
                 json.dumps(s.get("items",[])), s.get("created_at"))
            )
        except Exception as e:
            log.warning(f"sale insert skip: {e}")

    # ── Stock movements ───────────────────────────────────────────────────────
    for m in d.get("movements", []):
        try:
            db.execute("""INSERT OR IGNORE INTO stock_events
                (shop_id,local_id,product_name,movement_type,quantity,reference,notes,local_ts)
                VALUES (?,?,?,?,?,?,?,?)""",
                (shop_id, m["id"], m.get("product_name"), m.get("movement_type"),
                 m.get("quantity"), m.get("reference"), m.get("notes"), m.get("created_at"))
            )
        except Exception as e:
            log.warning(f"move insert skip: {e}")

    # ── Daily snapshot ────────────────────────────────────────────────────────
    snap = d.get("snapshot")
    if snap:
        try:
            db.execute("""INSERT OR REPLACE INTO snapshots
                (shop_id,snap_date,total_revenue,num_sales,total_discounts,
                 by_payment_json,by_cashier_json,low_stock_count)
                VALUES (?,?,?,?,?,?,?,?)""",
                (shop_id, snap["date"], snap["total_revenue"], snap["num_sales"],
                 snap["total_discounts"], json.dumps(snap.get("by_payment",[])),
                 json.dumps(snap.get("by_cashier",[])), snap.get("low_stock_count",0))
            )
        except Exception as e:
            log.warning(f"snapshot insert skip: {e}")

    # ── Low stock alerts ──────────────────────────────────────────────────────
    low = d.get("low_stock", [])
    if low:
        try:
            db.execute("""INSERT INTO alerts (shop_id,alert_type,payload_json)
                VALUES (?,?,?)""",
                (shop_id, "low_stock", json.dumps(low))
            )
        except Exception as e:
            log.warning(f"alert insert skip: {e}")

    # Update last_seen
    db.execute("UPDATE shops SET last_seen=? WHERE id=?",
               (datetime.utcnow().isoformat(), shop_id))
    db.commit()
    return ok(message="Received")

# ── Owner login ────────────────────────────────────────────────────────────────
@app.route("/api/owner/login", methods=["POST"])
def owner_login():
    d     = request.get_json(force=True) or {}
    email = d.get("email","").strip().lower()
    pw    = d.get("password","")

    db  = get_db()
    row = db.execute(
        "SELECT id,name,owner_pw FROM shops WHERE owner_email=?", (email,)
    ).fetchone()

    if not row or row["owner_pw"] != _hash(pw):
        return err("Invalid email or password", 401)

    token = _new_token(row["id"])
    return ok(token=token, shop_id=row["id"], shop_name=row["name"])

@app.route("/api/owner/logout", methods=["POST"])
@require_token
def owner_logout():
    auth  = request.headers.get("Authorization","")
    token = auth.replace("Bearer ","").strip()
    db    = get_db()
    db.execute("DELETE FROM sessions WHERE token=?", (token,))
    db.commit()
    return ok(message="Logged out")

# ── Dashboard data endpoints ───────────────────────────────────────────────────
@app.route("/api/dashboard/summary")
@require_token
def dashboard_summary():
    """Today's KPI snapshot."""
    shop_id = g.shop_id
    db      = get_db()
    today   = str(date.today())

    snap = db.execute(
        "SELECT * FROM snapshots WHERE shop_id=? AND snap_date=?",
        (shop_id, today)
    ).fetchone()

    shop = db.execute("SELECT name, last_seen FROM shops WHERE id=?", (shop_id,)).fetchone()

    unread_alerts = db.execute(
        "SELECT COUNT(*) as c FROM alerts WHERE shop_id=? AND is_read=0", (shop_id,)
    ).fetchone()["c"]

    if snap:
        return ok(
            shop_name      = shop["name"] if shop else "",
            last_seen      = shop["last_seen"] if shop else None,
            date           = snap["snap_date"],
            total_revenue  = snap["total_revenue"],
            num_sales      = snap["num_sales"],
            total_discounts= snap["total_discounts"],
            by_payment     = json.loads(snap["by_payment_json"] or "[]"),
            by_cashier     = json.loads(snap["by_cashier_json"] or "[]"),
            low_stock_count= snap["low_stock_count"],
            unread_alerts  = unread_alerts,
        )
    return ok(
        shop_name     = shop["name"] if shop else "",
        last_seen     = shop["last_seen"] if shop else None,
        date          = today,
        total_revenue = 0, num_sales=0, total_discounts=0,
        by_payment=[], by_cashier=[],
        low_stock_count=0, unread_alerts=unread_alerts,
    )

@app.route("/api/dashboard/live-feed")
@require_token
def live_feed():
    """Last 50 transactions for the live feed."""
    shop_id = g.shop_id
    db      = get_db()
    rows    = db.execute("""
        SELECT invoice, customer_name, cashier, total,
               payment_method, status, local_ts
        FROM sales_events
        WHERE shop_id=?
        ORDER BY id DESC LIMIT 50
    """, (shop_id,)).fetchall()
    return ok([dict(r) for r in rows])

@app.route("/api/dashboard/sales-trend")
@require_token
def sales_trend():
    """Revenue per day for the last 30 days."""
    shop_id = g.shop_id
    db      = get_db()
    rows    = db.execute("""
        SELECT snap_date as day, total_revenue as revenue, num_sales as num
        FROM snapshots
        WHERE shop_id=?
        ORDER BY snap_date DESC LIMIT 30
    """, (shop_id,)).fetchall()
    return ok(list(reversed([dict(r) for r in rows])))

@app.route("/api/dashboard/cashier-performance")
@require_token
def cashier_performance():
    """Per-cashier totals for today."""
    shop_id = g.shop_id
    db      = get_db()
    today   = str(date.today())
    snap    = db.execute(
        "SELECT by_cashier_json FROM snapshots WHERE shop_id=? AND snap_date=?",
        (shop_id, today)
    ).fetchone()
    data    = json.loads(snap["by_cashier_json"]) if snap else []
    return ok(data)

@app.route("/api/dashboard/sales-history")
@require_token
def sales_history():
    shop_id = g.shop_id
    db      = get_db()
    days    = int(request.args.get("days", 30))
    since   = (date.today() - timedelta(days=days)).isoformat()
    rows    = db.execute("""
        SELECT invoice, customer_name, cashier, subtotal, discount,
               total, payment_method, status, local_ts, items_json
        FROM sales_events
        WHERE shop_id=? AND local_ts >= ?
        ORDER BY id DESC LIMIT 500
    """, (shop_id, since)).fetchall()
    result = []
    for r in rows:
        d = dict(r)
        d["items"] = json.loads(d.pop("items_json") or "[]")
        result.append(d)
    return ok(result)

@app.route("/api/dashboard/alerts")
@require_token
def get_alerts():
    shop_id = g.shop_id
    db      = get_db()
    rows    = db.execute("""
        SELECT id, alert_type, payload_json, is_read, created_at
        FROM alerts WHERE shop_id=?
        ORDER BY id DESC LIMIT 50
    """, (shop_id,)).fetchall()
    result = []
    for r in rows:
        d = dict(r)
        d["payload"] = json.loads(d.pop("payload_json") or "[]")
        result.append(d)
    return ok(result)

@app.route("/api/dashboard/alerts/read-all", methods=["POST"])
@require_token
def mark_alerts_read():
    shop_id = g.shop_id
    db      = get_db()
    db.execute("UPDATE alerts SET is_read=1 WHERE shop_id=?", (shop_id,))
    db.commit()
    return ok(message="All alerts marked read")

@app.route("/api/dashboard/stock-movements")
@require_token
def remote_stock_movements():
    shop_id = g.shop_id
    db      = get_db()
    rows    = db.execute("""
        SELECT product_name, movement_type, quantity, reference, notes, local_ts
        FROM stock_events
        WHERE shop_id=?
        ORDER BY id DESC LIMIT 200
    """, (shop_id,)).fetchall()
    return ok([dict(r) for r in rows])

@app.route("/api/dashboard/profile")
@require_token
def profile():
    shop_id = g.shop_id
    db      = get_db()
    row     = db.execute(
        "SELECT id,name,owner_email,created_at,last_seen FROM shops WHERE id=?",
        (shop_id,)
    ).fetchone()
    return ok(dict(row)) if row else err("Shop not found", 404)

# ── Startup ────────────────────────────────────────────────────────────────────
with app.app_context():
    init_db()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    app.run(host="0.0.0.0", port=port, debug=DEV_MODE)
