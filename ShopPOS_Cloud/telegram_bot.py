"""
ShopPOS Telegram Bot
====================
Optional add-on. Run this alongside the relay API to send the owner
real-time Telegram notifications and respond to commands.

Setup:
  1. Message @BotFather on Telegram → /newbot → get BOT_TOKEN
  2. Start a chat with your bot, send /start to get your CHAT_ID
  3. Set env vars: BOT_TOKEN, OWNER_CHAT_ID, RELAY_URL, RELAY_SHOP_ID, RELAY_SHOP_KEY
  4. Run:  python telegram_bot.py

Commands the owner can send:
  /status      — Today's revenue, sales count, last sync time
  /sales       — Last 5 transactions
  /lowstock    — All items below reorder level
  /cashiers    — Today's per-cashier breakdown
  /help        — List commands
"""

import os
import json
import time
import threading
import logging
import urllib.request
import urllib.parse
from datetime import datetime

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("shoppos.bot")

BOT_TOKEN      = os.environ.get("BOT_TOKEN", "")
OWNER_CHAT_ID  = os.environ.get("OWNER_CHAT_ID", "")
RELAY_URL      = os.environ.get("RELAY_URL", "").rstrip("/")
RELAY_SHOP_ID  = os.environ.get("RELAY_SHOP_ID", "")
RELAY_SHOP_KEY = os.environ.get("RELAY_SHOP_KEY", "")

TELEGRAM_API   = f"https://api.telegram.org/bot{BOT_TOKEN}"
POLL_INTERVAL  = 30          # seconds between alert checks
ALERT_COOLDOWN = 300         # min 5 min between same-type alerts


# ── Telegram helpers ──────────────────────────────────────────────────────────
def tg_post(method, data):
    try:
        body = json.dumps(data).encode()
        req  = urllib.request.Request(
            f"{TELEGRAM_API}/{method}",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read())
    except Exception as e:
        log.error(f"Telegram {method} failed: {e}")
        return None


def send(chat_id, text, parse_mode="HTML"):
    return tg_post("sendMessage", {
        "chat_id":    chat_id,
        "text":       text,
        "parse_mode": parse_mode,
    })


def send_owner(text):
    if OWNER_CHAT_ID:
        send(OWNER_CHAT_ID, text)


# ── Relay API helper ──────────────────────────────────────────────────────────
_TOKEN_CACHE = {"token": "", "expires": 0}


def _owner_token():
    """Get a cached owner JWT from relay. Needs OWNER_EMAIL and OWNER_PW env vars."""
    if time.time() < _TOKEN_CACHE["expires"]:
        return _TOKEN_CACHE["token"]
    email = os.environ.get("OWNER_EMAIL", "")
    pw    = os.environ.get("OWNER_PW_HASH", "")
    if not email or not pw:
        log.warning("Set OWNER_EMAIL and OWNER_PW_HASH for relay access")
        return ""
    try:
        body = json.dumps({"email": email, "password": pw}).encode()
        req  = urllib.request.Request(
            f"{RELAY_URL}/api/owner/login",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            resp = json.loads(r.read())
        if resp.get("ok"):
            _TOKEN_CACHE["token"]   = resp["token"]
            _TOKEN_CACHE["expires"] = time.time() + 3600 * 20   # 20h
            return _TOKEN_CACHE["token"]
    except Exception as e:
        log.error(f"Token refresh failed: {e}")
    return ""


def relay_get(path):
    token = _owner_token()
    if not token:
        return None
    try:
        req = urllib.request.Request(
            f"{RELAY_URL}{path}",
            headers={"Authorization": f"Bearer {token}"},
            method="GET"
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read())
    except Exception as e:
        log.error(f"relay GET {path} failed: {e}")
        return None


def fmt(n):
    v = float(n or 0)
    return f"GHS {v:,.2f}"


# ── Command handlers ──────────────────────────────────────────────────────────
def cmd_status(chat_id):
    r = relay_get("/api/dashboard/summary")
    if not r or not r.get("ok"):
        send(chat_id, "❌ Could not fetch status. Check relay connection."); return

    d = r.get("data") or r
    seen = d.get("last_seen","")
    if seen:
        diff = (datetime.utcnow() - datetime.fromisoformat(seen[:19])).total_seconds() / 60
        seen_txt = "just now" if diff < 2 else f"{int(diff)}m ago"
    else:
        seen_txt = "never"

    send(chat_id, f"""📊 <b>ShopPOS Status — {d.get('date','today')}</b>

💰 Revenue:     <b>{fmt(d.get('total_revenue',0))}</b>
🧾 Sales:       <b>{d.get('num_sales',0)}</b>
🏷️ Discounts:  <b>{fmt(d.get('total_discounts',0))}</b>
⚠️ Low stock:  <b>{d.get('low_stock_count',0)} items</b>
🔔 Alerts:     <b>{d.get('unread_alerts',0)} unread</b>
🕒 Last sync:  <b>{seen_txt}</b>""")


def cmd_sales(chat_id):
    r = relay_get("/api/dashboard/live-feed")
    if not r or not r.get("ok"):
        send(chat_id, "❌ Could not fetch sales."); return

    rows = (r.get("data") or [])[:5]
    if not rows:
        send(chat_id, "🧾 No transactions yet today."); return

    lines = ["🧾 <b>Last 5 Transactions</b>\n"]
    for s in rows:
        ts = (s.get("local_ts") or "")[:16]
        lines.append(
            f"• <b>{s.get('invoice','—')}</b>  {fmt(s.get('total',0))}\n"
            f"  {s.get('cashier','—')} · {s.get('payment_method','—')} · {ts}"
        )
    send(chat_id, "\n".join(lines))


def cmd_lowstock(chat_id):
    r = relay_get("/api/dashboard/alerts")
    if not r or not r.get("ok"):
        send(chat_id, "❌ Could not fetch alerts."); return

    alerts = r.get("data") or []
    low_alerts = [a for a in alerts if a.get("alert_type") == "low_stock"]
    if not low_alerts:
        send(chat_id, "✅ No low-stock alerts."); return

    items = low_alerts[0].get("payload") or []
    if not items:
        send(chat_id, "✅ All stock levels OK."); return

    lines = [f"⚠️ <b>Low Stock ({len(items)} items)</b>\n"]
    for p in items[:15]:
        lines.append(f"• {p.get('name','?')} — <b>{p.get('quantity',0)} {p.get('unit','')}</b> (reorder at {p.get('reorder_level',10)})")
    send(chat_id, "\n".join(lines))


def cmd_cashiers(chat_id):
    r = relay_get("/api/dashboard/cashier-performance")
    if not r or not r.get("ok"):
        send(chat_id, "❌ Could not fetch cashier data."); return

    cs = r.get("data") or []
    if not cs:
        send(chat_id, "👤 No cashier activity today."); return

    lines = ["👤 <b>Cashier Performance — Today</b>\n"]
    for c in cs:
        lines.append(f"• <b>{c.get('cashier','?')}</b>  {fmt(c.get('revenue',0))}  ({c.get('txn',0)} sales)")
    send(chat_id, "\n".join(lines))


def cmd_help(chat_id):
    send(chat_id, """🤖 <b>ShopPOS Bot Commands</b>

/status    — Today's KPI summary
/sales     — Last 5 transactions
/lowstock  — Items below reorder level
/cashiers  — Per-cashier breakdown
/help      — Show this message""")


COMMANDS = {
    "/status":   cmd_status,
    "/sales":    cmd_sales,
    "/lowstock": cmd_lowstock,
    "/cashiers": cmd_cashiers,
    "/help":     cmd_help,
    "/start":    cmd_help,
}


# ── Long-polling loop ─────────────────────────────────────────────────────────
_update_offset = 0

def poll_commands():
    global _update_offset
    while True:
        try:
            r = tg_post("getUpdates", {
                "offset":  _update_offset,
                "timeout": 20,
            })
            if r and r.get("ok"):
                for update in r.get("result", []):
                    _update_offset = update["update_id"] + 1
                    msg = update.get("message", {})
                    text    = (msg.get("text") or "").strip()
                    chat_id = str(msg.get("chat", {}).get("id", ""))
                    if not text or not chat_id:
                        continue
                    # Security: only answer the owner
                    if OWNER_CHAT_ID and chat_id != OWNER_CHAT_ID:
                        send(chat_id, "⛔ Unauthorized.")
                        continue
                    cmd = text.split()[0].lower().split("@")[0]
                    handler = COMMANDS.get(cmd)
                    if handler:
                        log.info(f"Command {cmd} from {chat_id}")
                        handler(chat_id)
                    else:
                        send(chat_id, f"Unknown command: {cmd}\nTry /help")
        except Exception as e:
            log.error(f"Poll error: {e}")
            time.sleep(5)


# ── Alert watcher ─────────────────────────────────────────────────────────────
_last_alert_ts = {}

def watch_alerts():
    """Periodically check relay for new unread alerts and notify owner."""
    while True:
        try:
            r = relay_get("/api/dashboard/summary")
            if r and r.get("ok"):
                d = r.get("data") or r
                unread = int(d.get("unread_alerts", 0))
                low    = int(d.get("low_stock_count", 0))

                now = time.time()

                if unread > 0:
                    last = _last_alert_ts.get("unread", 0)
                    if now - last > ALERT_COOLDOWN:
                        send_owner(f"🔔 You have <b>{unread}</b> unread alert(s) in ShopPOS Cloud.\nSend /lowstock for details.")
                        _last_alert_ts["unread"] = now

                if low > 0:
                    last = _last_alert_ts.get("lowstock", 0)
                    if now - last > ALERT_COOLDOWN * 6:  # max once per 30min
                        send_owner(f"⚠️ <b>{low}</b> product(s) are low on stock.\nSend /lowstock to see the list.")
                        _last_alert_ts["lowstock"] = now

        except Exception as e:
            log.error(f"Alert watch error: {e}")

        time.sleep(POLL_INTERVAL)


# ── Entry point ───────────────────────────────────────────────────────────────
if __name__ == "__main__":
    if not BOT_TOKEN:
        print("ERROR: Set BOT_TOKEN environment variable.")
        print("Get one from @BotFather on Telegram.")
        exit(1)

    if not RELAY_URL:
        print("ERROR: Set RELAY_URL environment variable.")
        exit(1)

    log.info(f"ShopPOS Telegram bot starting — relay: {RELAY_URL}")
    send_owner("🟢 <b>ShopPOS Bot is online.</b>\nSend /help to see available commands.")

    # Run alert watcher in background thread
    t = threading.Thread(target=watch_alerts, daemon=True, name="alert-watcher")
    t.start()

    # Run command polling in foreground
    log.info("Polling for commands…")
    poll_commands()
