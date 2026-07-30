# ShopPOS Cloud — Remote Access Extension
**Spider Software** — Monitor your shop from anywhere in the world

---

## What this adds to ShopPOS v5

| Feature | Where |
|---|---|
| 📡 Sync agent | Runs inside ShopPOS desktop, pushes data every 30s |
| ☁️ Relay API | Deploy once to Render (free), receives all data |
| 🌐 Owner dashboard | Browser app — works on phone, tablet, laptop |
| 🤖 Telegram bot | Optional, sends alerts + answers commands |

---

## Architecture

```
ShopPOS Desktop (your shop PC)
    └── Sync Agent (Python thread)
            │  pushes every 30s over HTTPS
            ▼
    ShopPOS Cloud Relay (Render / any VPS)
    ├── relay_api/app.py   ← Flask REST API
    └── relay_data/        ← SQLite (dev) or PostgreSQL (prod)
            │  serves on demand
            ▼
    Owner Clients
    ├── dashboard/index.html  ← Web dashboard (any browser)
    └── telegram_bot.py       ← Telegram alerts + commands
```

---

## Quickstart (15 minutes)

### Step 1 — Deploy the relay to Render (free)

1. Create a free account at **render.com**
2. Click **New → Web Service**
3. Upload or connect the `relay_api/` folder
4. Set these environment variables in the Render dashboard:

   | Key | Value |
   |---|---|
   | `SECRET_KEY` | Any 64-char random string |
   | `DATABASE_URL` | (leave blank for SQLite dev mode) |

5. Set **Start Command** to:
   ```
   gunicorn app:app --bind 0.0.0.0:$PORT --workers 2
   ```
6. Click **Deploy** — Render gives you a URL like:
   `https://shoppos-relay-xxxx.onrender.com`

### Step 2 — Enable in ShopPOS desktop

1. Open ShopPOS → Sidebar → **🌐 Remote Access**
2. Enter:
   - **Relay URL**: `https://shoppos-relay-xxxx.onrender.com`
   - **Owner Email**: your email address
   - **Password**: choose any password
3. Click **Enable Remote Access**

ShopPOS will register your shop with the relay and start syncing immediately.

### Step 3 — Open the dashboard

Open `dashboard/index.html` in any browser, or host it on:
- **Netlify** (drag & drop the file, free)
- **Vercel** (free static hosting)
- GitHub Pages

Enter your relay URL and credentials to sign in.

---

## Owner Dashboard Pages

| Page | What you see |
|---|---|
| **Overview** | Today's KPIs, 30-day revenue chart, payment breakdown, cashier summary |
| **Live Feed** | Real-time transaction stream, auto-refreshes every 30s |
| **Cashiers** | Per-cashier revenue cards for today |
| **Sales** | Full transaction history (7 / 30 / 90 days) |
| **Stock** | All stock movements pushed from the shop |
| **Alerts** | Low-stock alerts with product details |
| **Setup** | Connection status, shop profile, setup guide |

---

## Telegram Bot (optional)

### Setup

1. Message **@BotFather** on Telegram → `/newbot` → copy the token
2. Start a chat with your new bot, send `/start`
3. Get your chat ID from: `https://api.telegram.org/bot<TOKEN>/getUpdates`
4. Set environment variables and run:

```bash
export BOT_TOKEN=your_token
export OWNER_CHAT_ID=your_chat_id
export RELAY_URL=https://shoppos-relay-xxxx.onrender.com
export OWNER_EMAIL=owner@yourshop.com
export OWNER_PW_HASH=$(python -c "import hashlib; print(hashlib.sha256(b'yourpassword').hexdigest())")

python telegram_bot.py
```

### Commands

| Command | Response |
|---|---|
| `/status` | Today's revenue, sales, discounts, low-stock count |
| `/sales` | Last 5 transactions with amounts and cashier |
| `/lowstock` | All items below reorder level |
| `/cashiers` | Per-cashier revenue breakdown |
| `/help` | List all commands |

The bot also automatically sends you:
- 🔔 Alert notification when unread alerts appear (max once per 5 min)
- ⚠️ Low-stock warning (max once per 30 min)

---

## Data synced

Every 30 seconds ShopPOS pushes:

| Data | Details |
|---|---|
| **Sales** | Invoice, cashier, customer, items, totals, payment method |
| **Stock movements** | Product, delta, movement type, notes |
| **Low-stock list** | All products at or below reorder level |
| **Daily snapshot** | Revenue, sales count, per-cashier, per-payment totals |

Data flows **one way only**: shop → cloud. The cloud never writes back to your shop database.

---

## Security

- All traffic is HTTPS
- Desktop authenticates with a unique 64-char `shop_key` (never sent as plaintext — it's hashed in the relay DB)
- Owner dashboard uses 24-hour JWT sessions
- Telegram bot only responds to the configured `OWNER_CHAT_ID`
- Cloud relay stores only aggregated event data — full product catalogue and employee details stay local

---

## Production upgrade

The relay runs fine on Render's free tier (SQLite). For always-on production:

1. Add a PostgreSQL database in Render ($7/month) — set `DATABASE_URL` automatically
2. Upgrade the web service to Starter plan ($7/month) — eliminates cold-start delays
3. Total: **$14/month** for always-on, production-grade remote monitoring

---

## File structure

```
ShopPOS_Cloud/
├── relay_api/
│   ├── app.py            ← Flask relay server
│   ├── requirements.txt
│   ├── Procfile          ← Render/Heroku start command
│   ├── render.yaml       ← One-click Render deploy config
│   └── .env.example
├── dashboard/
│   └── index.html        ← Owner web dashboard (no build step)
├── telegram_bot.py       ← Optional Telegram bot
└── README.md

ShopPOS_Electron/python_api/remote/
├── __init__.py
└── sync_agent.py         ← Background sync thread (inside ShopPOS)
```

---

*ShopPOS Cloud Extension — Spider Software © 2025*
