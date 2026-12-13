import json
import os
import re
import sqlite3
import subprocess
import threading
import time
import telebot
from flask import Flask
from telebot import types

try:
    import psutil

    HAS_PSUTIL = True
except ImportError:
    HAS_PSUTIL = False

# ================= ব্যাকগ্রাউন্ড ওয়েব সার্ভার (Keep-Alive) =================
app = Flask(__name__)


@app.route("/")
def home():
    return "Bot is alive and running!", 200


def run_web_server():
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)


# =========================================================================

# ================= কনফিগারেশন (Environment Variables + Fallback) =================
BOT_TOKEN = os.environ.get(
    "BOT_TOKEN", "9292821409:AAHIm7n-VsbbNETn2A3NLu0XQtmE6MCLaFg"
).strip()

raw_admin_ids = os.environ.get("ADMIN_IDS", "9273670444")
ADMIN_IDS = [
    int(x.strip())
    for x in re.split(r"[,\s]+", raw_admin_ids)
    if x.strip().isdigit()
]
if not ADMIN_IDS:
    ADMIN_IDS = [9273670444]

ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "@Jihadvai607").strip()

# পারসিস্টেন্ট ডিস্ক থাকলে (যেমন: /var/data) STORAGE_DIR ও DB_PATH সেখানে দিলে রিস্টার্টে ডেটা সুরক্ষিত থাকে
BASE_STORAGE_DIR = os.environ.get("STORAGE_DIR", ".").strip() or "."
os.makedirs(BASE_STORAGE_DIR, exist_ok=True)

UPLOAD_DIR = os.path.join(BASE_STORAGE_DIR, "hosted_bots")
LOG_DIR = os.path.join(BASE_STORAGE_DIR, "bot_logs")
DB_FILE = os.environ.get(
    "DB_PATH", os.path.join(BASE_STORAGE_DIR, "bot_hosting.db")
).strip()

os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(LOG_DIR, exist_ok=True)
if os.path.dirname(DB_FILE):
    os.makedirs(os.path.dirname(DB_FILE), exist_ok=True)

# মেয়াদ চেক করার ইন্টারভাল (সেকেন্ডে) ও ২৪ ঘণ্টা আগে সতর্কবার্তা
EXPIRY_CHECK_INTERVAL = int(os.environ.get("EXPIRY_CHECK_INTERVAL", "60"))
WARN_BEFORE_SECONDS = 24 * 3600

PAYMENT_INFO = (
    "💳 **পেমেন্ট মাধ্যমসমূহ:**\n"
    "• **bKash / Nagad (Send Money):** `01XXXXXXXXX` (Personal)\n"
    "• **Binance Pay ID:** `YOUR_BINANCE_UID`\n\n"
    "পেমেন্ট করার পর **Transaction ID** অথবা **যে বিকাশ/নগদ নম্বর থেকে টাকা পাঠিয়েছেন তার শেষ ৩-৪টি ডিজিট** পাঠান (যেমন: `4829` অথবা `TXN987654`)।\n"
    "📸 চাইলে **টাকা পাঠানোর স্ক্রিনশট** (ক্যাপশনে নম্বর/TxID সহ বা স্ক্রিনশট একাই) পাঠাতে পারেন।"
)
# ==============================================================================

bot = telebot.TeleBot(BOT_TOKEN)
db_lock = threading.Lock()
running_processes = {}

DEFAULT_PLANS_DATA = [
    # (plan_key, name, price, file_limit, ram_mb, days, duration_seconds, duration_label)
    ("free_1h", "Free Trial (1 Hour)", 0.0, 1, 128, 1, 3600, "১ ঘণ্টা"),
    ("month_1", "1 Month Plan", 250.0, 2, 256, 30, 30 * 86400, "৩০ দিন (১ মাস)"),
    ("month_2", "2 Months Plan", 450.0, 4, 256, 60, 60 * 86400, "৬০ দিন (২ মাস)"),
    ("month_3", "3 Months Plan", 600.0, 5, 512, 90, 90 * 86400, "৯০ দিন (৩ মাস)"),
]


def get_conn():
    conn = sqlite3.connect(DB_FILE, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _ensure_column(cur, table, col_name, col_def):
    cur.execute(f"PRAGMA table_info({table})")
    cols = {r["name"] for r in cur.fetchall()}
    if col_name not in cols:
        cur.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def}")


def _format_duration_label(seconds, fallback_days=0):
    sec = float(seconds or 0)
    if sec <= 0 and fallback_days:
        sec = float(fallback_days) * 86400.0
    if sec < 3600:
        mins = max(1, int(round(sec / 60)))
        return f"{mins} মিনিট"
    if sec < 86400:
        hrs = int(sec // 3600)
        rem_mins = int((sec % 3600) // 60)
        return f"{hrs} ঘণ্টা {rem_mins} মিনিট" if rem_mins else f"{hrs} ঘণ্টা"
    days = round(sec / 86400.0, 1)
    days_int = int(days) if days.is_integer() else days
    if days_int == 30:
        return "৩০ দিন (১ মাস)"
    if days_int == 60:
        return "৬০ দিন (২ মাস)"
    if days_int == 90:
        return "৯০ দিন (৩ মাস)"
    return f"{days_int} দিন"


def _format_remaining_time(seconds_left):
    if seconds_left <= 0:
        return "মেয়াদ শেষ"
    if seconds_left < 3600:
        mins = max(1, int(seconds_left // 60))
        return f"প্রায় {mins} মিনিট বাকি"
    if seconds_left < 86400:
        hrs = int(seconds_left // 3600)
        mins = int((seconds_left % 3600) // 60)
        return f"প্রায় {hrs} ঘণ্টা {mins} মিনিট বাকি" if mins else f"প্রায় {hrs} ঘণ্টা বাকি"
    rem_days = max(1, int(seconds_left // 86400))
    return f"প্রায় {rem_days} দিন বাকি"


def init_db():
    with db_lock:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id TEXT PRIMARY KEY,
                username TEXT DEFAULT '',
                plan TEXT DEFAULT 'Free',
                file_limit INTEGER DEFAULT 0,
                ram_mb INTEGER DEFAULT 128,
                expiry REAL DEFAULT 0,
                banned INTEGER DEFAULT 0,
                warned_24h INTEGER DEFAULT 0,
                expired_notified INTEGER DEFAULT 0,
                files_json TEXT DEFAULT '[]'
            )
            """)
        _ensure_column(cur, "users", "warned_24h", "INTEGER DEFAULT 0")
        _ensure_column(cur, "users", "expired_notified", "INTEGER DEFAULT 0")

        cur.execute("""
            CREATE TABLE IF NOT EXISTS plans (
                plan_key TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                price REAL NOT NULL,
                file_limit INTEGER NOT NULL,
                ram_mb INTEGER DEFAULT 256,
                days INTEGER NOT NULL,
                duration_seconds REAL DEFAULT 2592000,
                duration_label TEXT DEFAULT ''
            )
            """)
        _ensure_column(cur, "plans", "duration_seconds", "REAL DEFAULT 2592000")
        _ensure_column(cur, "plans", "duration_label", "TEXT DEFAULT ''")

        cur.execute("""
            UPDATE plans
            SET duration_seconds = days * 86400.0
            WHERE duration_seconds IS NULL OR duration_seconds <= 0
            """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS used_txids (
                txid TEXT PRIMARY KEY
            )
            """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS pending_payments (
                req_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                username TEXT DEFAULT '',
                plan_key TEXT NOT NULL,
                txid TEXT NOT NULL,
                proof_type TEXT DEFAULT 'Transaction ID',
                photo_file_id TEXT DEFAULT ''
            )
            """)
        _ensure_column(
            cur, "pending_payments", "photo_file_id", "TEXT DEFAULT ''"
        )

        cur.executemany(
            """
            INSERT OR IGNORE INTO plans
                (plan_key, name, price, file_limit, ram_mb, days, duration_seconds, duration_label)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            DEFAULT_PLANS_DATA,
        )

        conn.commit()
        conn.close()


def _row_to_user_dict(row):
    try:
        files = json.loads(row["files_json"] or "[]")
    except Exception:
        files = []
    return {
        "username": row["username"] or "",
        "plan": row["plan"] or "Free",
        "limit": int(row["file_limit"] or 0),
        "ram_mb": int(row["ram_mb"] or 128),
        "expiry": float(row["expiry"] or 0),
        "banned": bool(row["banned"]),
        "warned_24h": bool(row["warned_24h"]),
        "expired_notified": bool(row["expired_notified"]),
        "files": files,
    }


def is_admin_id(uid, username=""):
    uname = (username or "").lower().lstrip("@")
    admin_uname = ADMIN_USERNAME.lower().lstrip("@")
    return int(uid) in ADMIN_IDS or (bool(admin_uname) and uname == admin_uname)


def is_admin(obj):
    user = getattr(obj, "from_user", None)
    if not user:
        return False
    return is_admin_id(user.id, user.username or "")


def ensure_user(message):
    user_id = str(message.from_user.id)
    uname = message.from_user.username or ""
    admin_flag = is_admin(message)

    with db_lock:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
        row = cur.fetchone()
        if row is None:
            plan = "Admin" if admin_flag else "Free"
            limit_val = 9999 if admin_flag else 0
            ram_val = 1024 if admin_flag else 128
            expiry_val = 9999999999.0 if admin_flag else 0.0
            cur.execute(
                """
                INSERT INTO users (user_id, username, plan, file_limit, ram_mb, expiry, banned, warned_24h, expired_notified, files_json)
                VALUES (?, ?, ?, ?, ?, ?, 0, 0, 0, '[]')
                """,
                (user_id, uname, plan, limit_val, ram_val, expiry_val),
            )
            conn.commit()
            cur.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
            row = cur.fetchone()
        elif uname and uname != (row["username"] or ""):
            cur.execute(
                "UPDATE users SET username = ? WHERE user_id = ?",
                (uname, user_id),
            )
            conn.commit()
            cur.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
            row = cur.fetchone()

        conn.close()
        return _row_to_user_dict(row)


def get_user_record(user_id_str):
    with db_lock:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT * FROM users WHERE user_id = ?", (str(user_id_str),))
        row = cur.fetchone()
        conn.close()
        return _row_to_user_dict(row) if row else None


def update_user_files(user_id_str, files_list):
    with db_lock:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute(
            "UPDATE users SET files_json = ? WHERE user_id = ?",
            (json.dumps(files_list, ensure_ascii=False), str(user_id_str)),
        )
        conn.commit()
        conn.close()


def apply_plan_to_user(
    user_id_str, plan_name, file_limit, ram_mb, days, duration_seconds=None
):
    uid = str(user_id_str)
    now = time.time()
    dur_sec = (
        float(duration_seconds)
        if duration_seconds is not None and float(duration_seconds) > 0
        else float(days) * 86400.0
    )
    with db_lock:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT * FROM users WHERE user_id = ?", (uid,))
        row = cur.fetchone()
        current_expiry = float(row["expiry"] or 0) if row else 0.0
        base_time = current_expiry if current_expiry > now else now
        new_expiry = base_time + dur_sec
        new_warned = 0 if (new_expiry - now) > WARN_BEFORE_SECONDS else 1

        if row is None:
            cur.execute(
                """
                INSERT INTO users (user_id, username, plan, file_limit, ram_mb, expiry, banned, warned_24h, expired_notified, files_json)
                VALUES (?, '', ?, ?, ?, ?, 0, ?, 0, '[]')
                """,
                (
                    uid,
                    plan_name,
                    int(file_limit),
                    int(ram_mb),
                    new_expiry,
                    new_warned,
                ),
            )
        else:
            cur.execute(
                """
                UPDATE users
                SET plan = ?, file_limit = ?, ram_mb = ?, expiry = ?, warned_24h = ?, expired_notified = 0
                WHERE user_id = ?
                """,
                (
                    plan_name,
                    int(file_limit),
                    int(ram_mb),
                    new_expiry,
                    new_warned,
                    uid,
                ),
            )
        conn.commit()
        conn.close()


def extend_user_days(user_id_str, extra_days):
    uid = str(user_id_str)
    now = time.time()
    with db_lock:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT * FROM users WHERE user_id = ?", (uid,))
        row = cur.fetchone()
        if row is None:
            conn.close()
            return False
        current_expiry = float(row["expiry"] or 0)
        base_time = current_expiry if current_expiry > now else now
        new_expiry = base_time + (float(extra_days) * 86400.0)
        new_warned = 0 if (new_expiry - now) > WARN_BEFORE_SECONDS else 1
        cur.execute(
            """
            UPDATE users
            SET expiry = ?, warned_24h = ?, expired_notified = 0
            WHERE user_id = ?
            """,
            (new_expiry, new_warned, uid),
        )
        conn.commit()
        conn.close()
        return True


def set_user_ban(user_id_str, banned: bool):
    uid = str(user_id_str)
    val = 1 if banned else 0
    with db_lock:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT user_id FROM users WHERE user_id = ?", (uid,))
        if cur.fetchone() is None:
            cur.execute(
                """
                INSERT INTO users (user_id, username, plan, file_limit, ram_mb, expiry, banned, warned_24h, expired_notified, files_json)
                VALUES (?, '', 'Free', 0, 128, 0, ?, 0, 0, '[]')
                """,
                (uid, val),
            )
        else:
            cur.execute(
                "UPDATE users SET banned = ? WHERE user_id = ?", (val, uid)
            )
        conn.commit()
        conn.close()


def get_all_plans():
    plans = {}
    with db_lock:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT * FROM plans")
        for row in cur.fetchall():
            days_val = int(row["days"] or 0)
            dur_sec = float(row["duration_seconds"] or 0)
            if dur_sec <= 0:
                dur_sec = float(days_val) * 86400.0
            dur_label = row["duration_label"] or _format_duration_label(
                dur_sec, days_val
            )
            plans[row["plan_key"]] = {
                "name": row["name"],
                "price": float(row["price"]),
                "limit": int(row["file_limit"]),
                "ram_mb": int(row["ram_mb"]),
                "days": days_val,
                "duration_seconds": dur_sec,
                "duration_label": dur_label,
            }
        conn.close()
    return plans


def get_stats_counts():
    with db_lock:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) AS c FROM users")
        total_users = cur.fetchone()["c"]
        cur.execute("SELECT COUNT(*) AS c FROM pending_payments")
        pending_cnt = cur.fetchone()["c"]
        conn.close()
    active_bots = sum(1 for p in running_processes.values() if p.poll() is None)
    return total_users, active_bots, pending_cnt


def get_pending_payments_list(limit=10):
    with db_lock:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute(
            "SELECT * FROM pending_payments ORDER BY rowid ASC LIMIT ?",
            (int(limit),),
        )
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()
    return rows


def parse_payment_proof(raw_text: str, has_photo: bool = False):
    cleaned = (raw_text or "").strip()
    if not cleaned:
        if has_photo:
            return True, "স্ক্রিনশট সংযুক্ত", "পেমেন্ট স্ক্রিনশট", ""
        return (
            False,
            "",
            "",
            "❌ অনুগ্রহ করে Transaction ID, বিকাশ/নগদ নম্বরের শেষ ৩-৪টি ডিজিট অথবা টাকা পাঠানোর স্ক্রিনশট পাঠান।",
        )

    digits_only = re.sub(r"\D", "", cleaned)

    if re.fullmatch(r"\d{3,4}", cleaned):
        return (
            True,
            cleaned,
            f"বিকাশ/নগদ নম্বরের শেষ {len(cleaned)} ডিজিট",
            "",
        )

    if re.fullmatch(r"01\d{9}", digits_only):
        return True, digits_only[-4:], "বিকাশ/নগদ নম্বরের শেষ ৪ ডিজিট", ""

    if len(cleaned) >= 5:
        return True, cleaned, "Transaction ID", ""

    if has_photo:
        return True, cleaned, "স্ক্রিনশট + তথ্য", ""

    return (
        False,
        "",
        "",
        "❌ সঠিক Transaction ID (কমপক্ষে ৫ অক্ষর) অথবা বিকাশ/নগদ নম্বরের শেষ ৩-৪টি ডিজিট (যেমন: `4829`) দিন।",
    )


def main_menu(message):
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    markup.add(
        types.KeyboardButton("📤 ফাইল আপলোড করুন"),
        types.KeyboardButton("📂 আমার ফাইলসমূহ"),
        types.KeyboardButton("💎 প্ল্যান কিনুন"),
        types.KeyboardButton("👤 প্রোফাইল"),
        types.KeyboardButton("📊 সার্ভার স্ট্যাটাস"),
        types.KeyboardButton("📞 অ্যাডমিন সাপোর্ট"),
    )
    if is_admin(message):
        markup.add(types.KeyboardButton("⚙️ অ্যাডমিন প্যানেল"))
    return markup


def check_banned(message):
    user_id = str(message.from_user.id)
    if is_admin(message):
        return False
    rec = get_user_record(user_id)
    if rec and rec.get("banned"):
        bot.send_message(
            message.chat.id,
            "🚫 আপনার অ্যাকাউন্ট সাময়িকভাবে ব্লক করা হয়েছে। সাহায্যের জন্য অ্যাডমিনের সাথে যোগাযোগ করুন।",
        )
        return True
    return False


def get_process_stats(process_key):
    proc = running_processes.get(process_key)
    if not proc or proc.poll() is not None:
        return False, "⏹ বন্ধ (Stopped)", "N/A", "N/A"

    if HAS_PSUTIL:
        try:
            p = psutil.Process(proc.pid)
            ram_mb = round(p.memory_info().rss / (1024 * 1024), 1)
            cpu_pct = round(p.cpu_percent(interval=0.1), 1)
            return True, "🟢 চালু (Running)", f"{ram_mb} MB", f"{cpu_pct}%"
        except Exception:
            pass
    return True, "🟢 চালু (Running)", "Active", "Active"


def read_log_tail(user_id, file_name, lines=20):
    log_path = os.path.join(LOG_DIR, f"{user_id}_{file_name}.log")
    if not os.path.exists(log_path):
        return "কোনো লগ পাওয়া যায়নি।"
    with open(log_path, "r", encoding="utf-8", errors="replace") as f:
        content = f.readlines()
    if not content:
        return "লগ ফাইল খালি।"
    return "".join(content[-lines:])[-1500:]


def stop_user_bots(user_id_str):
    """নির্দিষ্ট ইউজারের চলমান সব সাব-বট প্রসেস বন্ধ করে এবং বন্ধ করা ফাইলের নাম ফেরত দেয়।"""
    prefix = f"{user_id_str}_"
    stopped_files = []
    for key in list(running_processes.keys()):
        if key.startswith(prefix):
            proc = running_processes.pop(key, None)
            if proc and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except Exception:
                    proc.kill()
            stopped_files.append(key[len(prefix) :])
    return stopped_files


def expiry_monitor_loop():
    """ব্যাকগ্রাউন্ডে ইউজারের প্ল্যানের মেয়াদ যাচাই করে, সতর্কবার্তা পাঠায় এবং মেয়াদ শেষ হলে বট বন্ধ করে।"""
    while True:
        try:
            now = time.time()
            with db_lock:
                conn = get_conn()
                cur = conn.cursor()
                cur.execute("SELECT * FROM users")
                rows = cur.fetchall()
                conn.close()

            for row in rows:
                uid = str(row["user_id"])
                uname = row["username"] or ""
                if not uid.isdigit() or is_admin_id(int(uid), uname):
                    continue

                expiry = float(row["expiry"] or 0)
                warned_24h = bool(row["warned_24h"])
                expired_notified = bool(row["expired_notified"])
                plan_name = row["plan"] or "Free"

                # ১. মেয়াদ শেষ হয়ে গেলে
                if expiry > 0 and now >= expiry:
                    stopped_files = stop_user_bots(uid)
                    if not expired_notified:
                        with db_lock:
                            conn = get_conn()
                            cur = conn.cursor()
                            cur.execute(
                                "UPDATE users SET expired_notified = 1 WHERE user_id = ?",
                                (uid,),
                            )
                            conn.commit()
                            conn.close()

                        stopped_msg = ""
                        if stopped_files:
                            joined = ", ".join(f"`{f}`" for f in stopped_files)
                            stopped_msg = f"\n⏹ আপনার চলমান বট ফাইল বন্ধ করা হয়েছে: {joined}"

                        try:
                            bot.send_message(
                                int(uid),
                                f"⏳ **আপনার {plan_name} প্ল্যানের মেয়াদ শেষ হয়ে গেছে!**{stopped_msg}\n\n"
                                "বটগুলো আবার চালু করতে **'💎 প্ল্যান কিনুন'** থেকে নতুন প্ল্যান নিন।",
                                parse_mode="Markdown",
                            )
                        except Exception:
                            pass

                # ২. ২৪ ঘণ্টার কম সময় বাকি থাকলে সতর্কবার্তা
                elif (
                    expiry > now
                    and (expiry - now) <= WARN_BEFORE_SECONDS
                    and not warned_24h
                ):
                    rem_text = _format_remaining_time(expiry - now)
                    with db_lock:
                        conn = get_conn()
                        cur = conn.cursor()
                        cur.execute(
                            "UPDATE users SET warned_24h = 1 WHERE user_id = ?",
                            (uid,),
                        )
                        conn.commit()
                        conn.close()

                    try:
                        bot.send_message(
                            int(uid),
                            f"⚠️ **মেয়াদ শেষ হওয়ার সতর্কবার্তা!**\n"
                            f"আপনার **{plan_name}** প্ল্যানের মেয়াদ **{rem_text}** শেষ হয়ে যাবে। "
                            "মেয়াদ শেষে আপনার হোস্টেড বটগুলো স্বয়ংক্রিয়ভাবে বন্ধ হয়ে যাবে।",
                            parse_mode="Markdown",
                        )
                    except Exception:
                        pass

        except Exception as e:
            print(f"Expiry monitor error: {e}")

        time.sleep(max(10, EXPIRY_CHECK_INTERVAL))


@bot.message_handler(commands=["start"])
def send_welcome(message):
    if check_banned(message):
        return
    ensure_user(message)
    text = (
        f"স্বাগতম **{message.from_user.first_name}**! 👋\n\n"
        "এটি একটি ২৪/৭ পাইথন টেলিগ্রাম বট হোস্টিং সিস্টেম।\n"
        "আপনার `.py` বট ফাইল আপলোড করে সহজেই পরিচালনা করতে পারবেন।"
    )
    bot.send_message(
        message.chat.id, text, parse_mode="Markdown", reply_markup=main_menu(message)
    )


@bot.message_handler(func=lambda m: m.text == "👤 প্রোফাইল")
def profile(message):
    if check_banned(message):
        return
    user_id = str(message.from_user.id)
    user = ensure_user(message)

    active = is_admin(message) or user.get("expiry", 0) > time.time()
    status = "✅ অ্যাক্টিভ" if active else "❌ মেয়াদ শেষ / প্ল্যান নেই"

    if is_admin(message):
        expiry_txt = "আনলিমিটেড"
    elif user.get("expiry", 0) > time.time():
        expiry_txt = _format_remaining_time(user["expiry"] - time.time())
    else:
        expiry_txt = "নেই"

    text = (
        f"👤 **আপনার প্রোফাইল তথ্য**\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🆔 ইউজার আইডি: `{user_id}`\n"
        f"📦 প্ল্যান: **{user.get('plan', 'Free')}**\n"
        f"📊 স্ট্যাটাস: {status}\n"
        f"⏳ মেয়াদ: **{expiry_txt}**\n"
        f"📁 ফাইল লিমিট: {len(user.get('files', []))} / {user.get('limit', 0)} টি\n"
        f"💾 RAM লিমিট: {user.get('ram_mb', 128)} MB"
    )
    bot.send_message(message.chat.id, text, parse_mode="Markdown")


@bot.message_handler(func=lambda m: m.text == "📊 সার্ভার স্ট্যাটাস")
def server_status(message):
    if check_banned(message):
        return
    total_running = sum(
        1 for k, p in running_processes.items() if p.poll() is None
    )
    if HAS_PSUTIL:
        ram = psutil.virtual_memory()
        cpu = psutil.cpu_percent(interval=0.2)
        ram_used = round(ram.used / (1024**3), 2)
        ram_total = round(ram.total / (1024**3), 2)
        text = (
            f"📊 **সার্ভার ও রিসোর্স স্ট্যাটাস**\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"🤖 চলমান বট: **{total_running}** টি\n"
            f"⚡ CPU ব্যবহার: **{cpu}%**\n"
            f"💾 RAM ব্যবহার: **{ram_used} GB / {ram_total} GB ({ram.percent}%)**"
        )
    else:
        text = (
            f"📊 **সার্ভার স্ট্যাটাস**\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"🤖 চলমান বট: **{total_running}** টি\n"
            f"ℹ️ বিস্তারিত RAM/CPU মিটারের জন্য `psutil` ইনস্টল করতে পারেন।"
        )
    bot.send_message(message.chat.id, text, parse_mode="Markdown")


@bot.message_handler(func=lambda m: m.text == "📤 ফাইল আপলোড করুন")
def ask_for_file(message):
    if check_banned(message):
        return
    user = ensure_user(message)

    if not is_admin(message):
        if user.get("expiry", 0) < time.time():
            stop_user_bots(str(message.from_user.id))
            bot.send_message(
                message.chat.id,
                "❌ আপনার কোনো অ্যাক্টিভ প্ল্যান নেই বা মেয়াদ শেষ হয়ে গেছে! প্রথমে **'💎 প্ল্যান কিনুন'** থেকে একটি প্ল্যান নিন।",
                parse_mode="Markdown",
            )
            return
        if len(user.get("files", [])) >= user.get("limit", 0):
            bot.send_message(
                message.chat.id,
                "⚠️ আপনার ফাইল লিমিট পূর্ণ হয়ে গেছে! পুরোনো ফাইল ডিলিট করুন বা প্ল্যান আপগ্রেড করুন।",
            )
            return

    msg = bot.send_message(
        message.chat.id,
        "📎 অনুগ্রহ করে আপনার পাইথন বট ফাইলটি পাঠান (ফাইলের শেষে `.py` থাকতে হবে, যেমন: `my_bot.py`):",
        parse_mode="Markdown",
    )
    bot.register_next_step_handler(msg, handle_uploaded_file)


def handle_uploaded_file(message):
    if check_banned(message):
        return
    if not message.document:
        bot.send_message(
            message.chat.id,
            "❌ দয়া করে একটি ডকুমেন্ট ফাইল (`.py`) পাঠান।",
            parse_mode="Markdown",
        )
        return

    file_name = os.path.basename(message.document.file_name or "")
    if not file_name.endswith(".py"):
        bot.send_message(
            message.chat.id,
            f"❌ `{file_name}` ফাইলটি গ্রহণ করা যায়নি!\nফাইলের নাম রিনেম করে শেষে `.py` লাগিয়ে (যেমন: `jihad_bot.py`) আবার পাঠান।",
            parse_mode="Markdown",
        )
        return

    user_id = str(message.from_user.id)
    file_info = bot.get_file(message.document.file_id)
    downloaded_file = bot.download_file(file_info.file_path)

    user_folder = os.path.join(UPLOAD_DIR, user_id)
    os.makedirs(user_folder, exist_ok=True)
    file_path = os.path.join(user_folder, file_name)

    with open(file_path, "wb") as f:
        f.write(downloaded_file)

    user = ensure_user(message)
    files_list = list(user.get("files", []))
    if file_name not in files_list:
        files_list.append(file_name)
        update_user_files(user_id, files_list)

    bot.send_message(
        message.chat.id,
        f"✅ `{file_name}` আপলোড হয়েছে! বট চালু করা হচ্ছে...",
        parse_mode="Markdown",
    )
    start_bot_process(message.chat.id, user_id, file_name, file_path)


def start_bot_process(chat_id, user_id, file_name, file_path):
    process_key = f"{user_id}_{file_name}"
    log_path = os.path.join(LOG_DIR, f"{process_key}.log")

    old_proc = running_processes.get(process_key)
    if old_proc and old_proc.poll() is None:
        old_proc.terminate()
        try:
            old_proc.wait(timeout=2)
        except Exception:
            old_proc.kill()

    log_file = open(log_path, "a", encoding="utf-8")
    log_file.write(
        f"\n--- Started at {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n"
    )
    log_file.flush()

    proc = subprocess.Popen(
        ["python", file_path], stdout=log_file, stderr=subprocess.STDOUT, text=True
    )
    running_processes[process_key] = proc

    time.sleep(2.5)
    if proc.poll() is not None:
        log_file.close()
        tail = read_log_tail(user_id, file_name, lines=12)
        if "No module named '" in tail:
            missing_pkg = tail.split("No module named '")[1].split("'")[0]
            markup = types.InlineKeyboardMarkup()
            markup.add(
                types.InlineKeyboardButton(
                    f"📥 ইনস্টল করুন: {missing_pkg}",
                    callback_data=f"install|{missing_pkg}|{user_id}|{file_name}",
                )
            )
            bot.send_message(
                chat_id,
                f"⚠️ `{file_name}` চালাতে **`{missing_pkg}`** প্যাকেজ প্রয়োজন। নিচে ক্লিক করে ইনস্টল করুন:",
                parse_mode="Markdown",
                reply_markup=markup,
            )
        else:
            bot.send_message(
                chat_id,
                f"❌ `{file_name}` রান হতে সমস্যা হয়েছে!\nলগ:\n```\n{tail[-600:]}\n```",
                parse_mode="Markdown",
            )
    else:
        bot.send_message(
            chat_id,
            f"🚀 `{file_name}` এখন লাইভ ও রানিং অবস্থায় আছে!",
            parse_mode="Markdown",
        )


@bot.callback_query_handler(func=lambda call: call.data.startswith("install|"))
def install_package_callback(call):
    _, pkg_name, user_id, file_name = call.data.split("|")
    bot.edit_message_text(
        f"⏳ `{pkg_name}` ইনস্টল হচ্ছে...",
        call.message.chat.id,
        call.message.message_id,
        parse_mode="Markdown",
    )
    pkg_map = {
        "telebot": "pyTelegramBotAPI",
        "bs4": "beautifulsoup4",
        "cv2": "opencv-python",
        "PIL": "Pillow",
    }
    install_name = pkg_map.get(pkg_name, pkg_name)
    res = subprocess.run(
        ["pip", "install", install_name], capture_output=True, text=True
    )
    if res.returncode == 0:
        bot.send_message(
            call.message.chat.id,
            f"✅ `{install_name}` ইনস্টল হয়েছে! বট পুনরায় চালু হচ্ছে...",
            parse_mode="Markdown",
        )
        file_path = os.path.join(UPLOAD_DIR, user_id, file_name)
        start_bot_process(call.message.chat.id, user_id, file_name, file_path)
    else:
        bot.send_message(
            call.message.chat.id,
            f"❌ `{install_name}` ইনস্টল ব্যর্থ:\n`{res.stderr[:300]}`",
            parse_mode="Markdown",
        )


@bot.message_handler(func=lambda m: m.text == "📂 আমার ফাইলসমূহ")
def my_files(message):
    if check_banned(message):
        return
    user_id = str(message.from_user.id)
    files = ensure_user(message).get("files", [])

    if not files:
        bot.send_message(message.chat.id, "📭 আপনার কোনো ফাইল আপলোড করা নেই।")
        return

    for f in files:
        process_key = f"{user_id}_{f}"
        _, status_txt, ram_txt, cpu_txt = get_process_stats(process_key)
        markup = types.InlineKeyboardMarkup(row_width=2)
        markup.add(
            types.InlineKeyboardButton(
                "🔄 রিস্টার্ট", callback_data=f"restart|{f}"
            ),
            types.InlineKeyboardButton("⏹ স্টপ", callback_data=f"stop|{f}"),
            types.InlineKeyboardButton("📜 লগ দেখুন", callback_data=f"log|{f}"),
            types.InlineKeyboardButton("🗑 ডিলিট", callback_data=f"del|{f}"),
        )
        info = (
            f"📄 ফাইল: `{f}`\n"
            f"স্ট্যাটাস: {status_txt} | RAM: {ram_txt} | CPU: {cpu_txt}"
        )
        bot.send_message(
            message.chat.id, info, parse_mode="Markdown", reply_markup=markup
        )


@bot.callback_query_handler(
    func=lambda call: call.data.startswith(("restart|", "stop|", "log|", "del|"))
)
def file_control(call):
    action, file_name = call.data.split("|", 1)
    user_id = str(call.from_user.id)
    process_key = f"{user_id}_{file_name}"
    file_path = os.path.join(UPLOAD_DIR, user_id, file_name)

    if action == "restart":
        rec = get_user_record(user_id)
        if not is_admin_id(call.from_user.id, call.from_user.username or ""):
            if not rec or float(rec.get("expiry", 0)) <= time.time():
                stop_user_bots(user_id)
                bot.answer_callback_query(
                    call.id, "প্ল্যানের মেয়াদ শেষ!", show_alert=True
                )
                bot.send_message(
                    call.message.chat.id,
                    "❌ আপনার প্ল্যানের মেয়াদ শেষ হয়ে গেছে। বট চালু করতে নতুন প্ল্যান নিন।",
                )
                return
        bot.answer_callback_query(call.id, "রিস্টার্ট হচ্ছে...")
        start_bot_process(call.message.chat.id, user_id, file_name, file_path)

    elif action == "stop":
        proc = running_processes.get(process_key)
        if proc and proc.poll() is None:
            proc.terminate()
        running_processes.pop(process_key, None)
        bot.edit_message_text(
            f"⏹ `{file_name}` বন্ধ করা হয়েছে।",
            call.message.chat.id,
            call.message.message_id,
            parse_mode="Markdown",
        )

    elif action == "log":
        bot.answer_callback_query(call.id, "লগ লোড হচ্ছে...")
        tail = read_log_tail(user_id, file_name, lines=20)
        bot.send_message(
            call.message.chat.id,
            f"📜 **`{file_name}` এর সর্বশেষ লগ:**\n```\n{tail}\n```",
            parse_mode="Markdown",
        )

    elif action == "del":
        proc = running_processes.get(process_key)
        if proc and proc.poll() is None:
            proc.terminate()
        running_processes.pop(process_key, None)

        if os.path.exists(file_path):
            os.remove(file_path)

        rec = get_user_record(user_id)
        if rec:
            files_list = [x for x in rec.get("files", []) if x != file_name]
            update_user_files(user_id, files_list)

        bot.edit_message_text(
            f"🗑 `{file_name}` ডিলিট করা হয়েছে।",
            call.message.chat.id,
            call.message.message_id,
            parse_mode="Markdown",
        )


def _format_price_bdt(price):
    val = float(price or 0)
    if val <= 0:
        return "ফ্রি (৳0)"
    return f"৳{int(val)}" if val.is_integer() else f"৳{val}"


@bot.message_handler(func=lambda m: m.text == "💎 প্ল্যান কিনুন")
def view_plans(message):
    if check_banned(message):
        return
    plans = get_all_plans()
    if not plans:
        bot.send_message(
            message.chat.id, "⚠️ বর্তমানে কোনো প্ল্যান সেট করা নেই।"
        )
        return

    markup = types.InlineKeyboardMarkup(row_width=1)
    for key, plan in plans.items():
        price_txt = _format_price_bdt(plan["price"])
        markup.add(
            types.InlineKeyboardButton(
                f"{plan['name']} - {price_txt} ({plan['limit']} বট / {plan['duration_label']})",
                callback_data=f"buy|{key}",
            )
        )
    bot.send_message(
        message.chat.id,
        "💎 **হোস্টিং প্যাকেজসমূহ:**\nএকটি প্ল্যান বেছে নিন:",
        parse_mode="Markdown",
        reply_markup=markup,
    )


@bot.callback_query_handler(func=lambda call: call.data.startswith("buy|"))
def buy_plan(call):
    plan_key = call.data.split("|", 1)[1]
    plans = get_all_plans()
    plan = plans.get(plan_key)
    if not plan:
        bot.answer_callback_query(call.id, "প্ল্যানটি পাওয়া যায়নি।")
        return

    if float(plan["price"]) <= 0:
        uid = str(call.from_user.id)
        apply_plan_to_user(
            uid,
            plan["name"],
            plan["limit"],
            plan["ram_mb"],
            plan["days"],
            duration_seconds=plan["duration_seconds"],
        )
        bot.answer_callback_query(call.id, "ফ্রি প্ল্যান চালু হয়েছে!")
        bot.send_message(
            call.message.chat.id,
            f"🎁 **{plan['name']}** অ্যাক্টিভ করা হয়েছে!\n"
            f"⏳ মেয়াদ: **{plan['duration_label']}** | 🤖 বট লিমিট: **{plan['limit']}**",
            parse_mode="Markdown",
        )
        return

    price_txt = _format_price_bdt(plan["price"])
    text = (
        f"💳 **প্ল্যান: {plan['name']}**\n"
        f"💰 মূল্য: **{price_txt}** | 🤖 লিমিট: **{plan['limit']} বট** | ⏳ মেয়াদ: **{plan['duration_label']}**\n\n"
        f"{PAYMENT_INFO}"
    )
    msg = bot.send_message(call.message.chat.id, text, parse_mode="Markdown")
    bot.register_next_step_handler(msg, submit_txid, plan_key)


def submit_txid(message, plan_key):
    if check_banned(message):
        return

    photo_file_id = ""
    if message.photo:
        photo_file_id = message.photo[-1].file_id

    raw_proof = (message.text or message.caption or "").strip()
    is_valid, proof_value, proof_type, err_msg = parse_payment_proof(
        raw_proof, has_photo=bool(photo_file_id)
    )
    if not is_valid:
        bot.send_message(message.chat.id, err_msg, parse_mode="Markdown")
        return

    user_id = str(message.from_user.id)
    uname = message.from_user.username or message.from_user.first_name or ""

    with db_lock:
        conn = get_conn()
        cur = conn.cursor()
        if proof_type == "Transaction ID":
            cur.execute("SELECT 1 FROM used_txids WHERE txid = ?", (proof_value,))
            if cur.fetchone():
                conn.close()
                bot.send_message(
                    message.chat.id,
                    "❌ এই Transaction ID ইতিমধ্যে ব্যবহৃত হয়েছে।",
                )
                return

        req_id = f"{user_id}_{int(time.time())}"
        cur.execute(
            """
            INSERT INTO pending_payments (req_id, user_id, username, plan_key, txid, proof_type, photo_file_id)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                req_id,
                user_id,
                uname,
                plan_key,
                proof_value,
                proof_type,
                photo_file_id,
            ),
        )
        conn.commit()
        conn.close()

    bot.send_message(
        message.chat.id,
        f"✅ আপনার পেমেন্ট রিকোয়েস্ট (**{proof_type}:** `{proof_value}`) অ্যাডমিনের কাছে পাঠানো হয়েছে। অনুমোদন পেলে প্ল্যান চালু হবে।",
        parse_mode="Markdown",
    )

    plans = get_all_plans()
    plan = plans.get(plan_key, {})
    admin_msg = (
        f"🔔 **নতুন পেমেন্ট রিকোয়েস্ট**\n"
        f"👤 ইউজার: `{user_id}` (@{message.from_user.username or 'N/A'})\n"
        f"📦 প্ল্যান: **{plan.get('name', plan_key)}**\n"
        f"🧾 ধরন: **{proof_type}**\n"
        f"🔢 তথ্য: `{proof_value}`"
        + ("\n📸 স্ক্রিনশট: সংযুক্ত আছে" if photo_file_id else "")
    )
    markup = types.InlineKeyboardMarkup()
    markup.add(
        types.InlineKeyboardButton(
            "✅ Approve", callback_data=f"approve_pay|{req_id}"
        ),
        types.InlineKeyboardButton(
            "❌ Reject", callback_data=f"reject_pay|{req_id}"
        ),
    )
    for aid in ADMIN_IDS:
        try:
            if photo_file_id:
                bot.send_photo(
                    aid,
                    photo_file_id,
                    caption=admin_msg,
                    parse_mode="Markdown",
                    reply_markup=markup,
                )
            else:
                bot.send_message(
                    aid, admin_msg, parse_mode="Markdown", reply_markup=markup
                )
        except Exception:
            pass


@bot.callback_query_handler(
    func=lambda call: call.data.startswith(("approve_pay|", "reject_pay|"))
)
def handle_payment_approval(call):
    if not is_admin(call):
        bot.answer_callback_query(
            call.id, "শুধুমাত্র অ্যাডমিন অনুমোদন করতে পারবেন।", show_alert=True
        )
        return

    action, req_id = call.data.split("|", 1)
    with db_lock:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute(
            "SELECT * FROM pending_payments WHERE req_id = ?", (req_id,)
        )
        req = cur.fetchone()
        if req is None:
            conn.close()
            bot.answer_callback_query(
                call.id, "রিকোয়েস্টটি পাওয়া যায়নি বা আগেই প্রসেস হয়েছে।"
            )
            return

        uid = req["user_id"]
        plan_key = req["plan_key"]
        txid = req["txid"]
        proof_type = req["proof_type"] or "Payment Proof"

        cur.execute("SELECT * FROM plans WHERE plan_key = ?", (plan_key,))
        plan_row = cur.fetchone()

        if action == "approve_pay" and plan_row is not None:
            if proof_type == "Transaction ID":
                cur.execute(
                    "INSERT OR IGNORE INTO used_txids (txid) VALUES (?)",
                    (txid,),
                )

            plan_cols = set(plan_row.keys())
            dur_sec = (
                float(plan_row["duration_seconds"] or 0)
                if "duration_seconds" in plan_cols
                else 0.0
            )
            if dur_sec <= 0:
                dur_sec = float(plan_row["days"] or 0) * 86400.0

            now = time.time()
            cur.execute("SELECT expiry FROM users WHERE user_id = ?", (uid,))
            urow = cur.fetchone()
            base_time = (
                float(urow["expiry"])
                if (urow and float(urow["expiry"] or 0) > now)
                else now
            )
            new_expiry = base_time + dur_sec
            new_warned = 0 if (new_expiry - now) > WARN_BEFORE_SECONDS else 1

            if urow is None:
                cur.execute(
                    """
                    INSERT INTO users (user_id, username, plan, file_limit, ram_mb, expiry, banned, warned_24h, expired_notified, files_json)
                    VALUES (?, '', ?, ?, ?, ?, 0, ?, 0, '[]')
                    """,
                    (
                        uid,
                        plan_row["name"],
                        int(plan_row["file_limit"]),
                        int(plan_row["ram_mb"]),
                        new_expiry,
                        new_warned,
                    ),
                )
            else:
                cur.execute(
                    """
                    UPDATE users
                    SET plan = ?, file_limit = ?, ram_mb = ?, expiry = ?, warned_24h = ?, expired_notified = 0
                    WHERE user_id = ?
                    """,
                    (
                        plan_row["name"],
                        int(plan_row["file_limit"]),
                        int(plan_row["ram_mb"]),
                        new_expiry,
                        new_warned,
                        uid,
                    ),
                )

            cur.execute("DELETE FROM pending_payments WHERE req_id = ?", (req_id,))
            conn.commit()
            conn.close()

            status_line = f"✅ Approved ({proof_type}): `{txid}` for `{uid}`"
            if call.message and call.message.photo:
                bot.edit_message_caption(
                    status_line,
                    call.message.chat.id,
                    call.message.message_id,
                    parse_mode="Markdown",
                )
            else:
                bot.edit_message_text(
                    status_line,
                    call.message.chat.id,
                    call.message.message_id,
                    parse_mode="Markdown",
                )
            try:
                bot.send_message(
                    int(uid),
                    f"🎉 আপনার **{plan_row['name']}** প্ল্যান অ্যাক্টিভ করা হয়েছে!",
                    parse_mode="Markdown",
                )
            except Exception:
                pass
        else:
            cur.execute("DELETE FROM pending_payments WHERE req_id = ?", (req_id,))
            conn.commit()
            conn.close()
            status_line = f"❌ Rejected ({proof_type}): `{txid}` for `{uid}`"
            if call.message and call.message.photo:
                bot.edit_message_caption(
                    status_line,
                    call.message.chat.id,
                    call.message.message_id,
                    parse_mode="Markdown",
                )
            else:
                bot.edit_message_text(
                    status_line,
                    call.message.chat.id,
                    call.message.message_id,
                    parse_mode="Markdown",
                )
            try:
                bot.send_message(
                    int(uid),
                    f"❌ আপনার পেমেন্ট রিকোয়েস্ট (`{txid}`) বাতিল করা হয়েছে।",
                )
            except Exception:
                pass


@bot.message_handler(func=lambda m: m.text == "📞 অ্যাডমিন সাপোর্ট")
def support(message):
    bot.send_message(
        message.chat.id, f"যেকোনো প্রয়োজনে যোগাযোগ করুন: {ADMIN_USERNAME}"
    )


@bot.message_handler(func=lambda m: m.text == "⚙️ অ্যাডমিন প্যানেল")
def admin_panel(message):
    if not is_admin(message):
        return
    total_users, active_bots, pending_cnt = get_stats_counts()

    markup = types.InlineKeyboardMarkup(row_width=1)
    markup.add(
        types.InlineKeyboardButton(
            f"📋 পেন্ডিং পেমেন্ট দেখুন ({pending_cnt})",
            callback_data="admin_view_pending",
        ),
        types.InlineKeyboardButton(
            "🛑 সব ইউজার বট বন্ধ করুন", callback_data="admin_stop_all"
        ),
    )

    text = (
        f"⚙️ **অ্যাডমিন কন্ট্রোল প্যানেল**\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"👥 মোট ইউজার: {total_users} জন\n"
        f"🤖 চলমান বট: {active_bots} টি\n"
        f"⏳ পেন্ডিং পেমেন্ট: {pending_cnt} টি\n\n"
        f"**কমান্ডসমূহ:**\n"
        f"• প্ল্যান যোগ: `/addplan নাম | দাম | লিমিট | দিন`\n"
        f"• প্ল্যান ডিলিট: `/delplan plan_key`\n"
        f"• প্ল্যান দেওয়া: `/grantplan ইউজার_আইডি | প্ল্যান_নাম | লিমিট | দিন`\n"
        f"• মেয়াদ বাড়ানো: `/extend ইউজার_আইডি | দিন`\n"
        f"• ব্যান / আনব্যান: `/ban ইউজার_আইডি` | `/unban ইউজার_আইডি`"
    )
    bot.send_message(
        message.chat.id, text, parse_mode="Markdown", reply_markup=markup
    )


@bot.callback_query_handler(
    func=lambda call: call.data == "admin_view_pending"
)
def admin_view_pending_payments(call):
    if not is_admin(call):
        bot.answer_callback_query(
            call.id, "শুধুমাত্র অ্যাডমিন এই বাটন ব্যবহার করতে পারবেন।", show_alert=True
        )
        return

    pending_list = get_pending_payments_list(limit=10)
    if not pending_list:
        bot.answer_callback_query(call.id, "কোনো পেন্ডিং পেমেন্ট নেই।")
        bot.send_message(
            call.message.chat.id, "📭 বর্তমানে কোনো পেন্ডিং পেমেন্ট রিকোয়েস্ট নেই।"
        )
        return

    bot.answer_callback_query(
        call.id, f"{len(pending_list)}টি পেন্ডিং পেমেন্ট দেখানো হচ্ছে।"
    )
    plans = get_all_plans()

    for req in pending_list:
        req_id = req["req_id"]
        uid = req["user_id"]
        uname = req.get("username") or "N/A"
        plan_key = req["plan_key"]
        plan_name = plans.get(plan_key, {}).get("name", plan_key)
        proof_type = req.get("proof_type") or "Payment Proof"
        txid = req["txid"]
        photo_file_id = req.get("photo_file_id") or ""

        msg_txt = (
            f"⏳ **পেন্ডিং পেমেন্ট রিকোয়েস্ট**\n"
            f"🆔 Request ID: `{req_id}`\n"
            f"👤 ইউজার: `{uid}` (@{uname})\n"
            f"📦 প্ল্যান: **{plan_name}**\n"
            f"🧾 ধরন: **{proof_type}**\n"
            f"🔢 তথ্য: `{txid}`"
        )
        markup = types.InlineKeyboardMarkup()
        markup.add(
            types.InlineKeyboardButton(
                "✅ Approve", callback_data=f"approve_pay|{req_id}"
            ),
            types.InlineKeyboardButton(
                "❌ Reject", callback_data=f"reject_pay|{req_id}"
            ),
        )
        try:
            if photo_file_id:
                bot.send_photo(
                    call.message.chat.id,
                    photo_file_id,
                    caption=msg_txt,
                    parse_mode="Markdown",
                    reply_markup=markup,
                )
            else:
                bot.send_message(
                    call.message.chat.id,
                    msg_txt,
                    parse_mode="Markdown",
                    reply_markup=markup,
                )
        except Exception:
            pass


@bot.callback_query_handler(func=lambda call: call.data == "admin_stop_all")
def admin_stop_all_bots(call):
    if not is_admin(call):
        bot.answer_callback_query(
            call.id, "শুধুমাত্র অ্যাডমিন এই বাটন ব্যবহার করতে পারবেন।", show_alert=True
        )
        return
    stopped = 0
    for key, proc in list(running_processes.items()):
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except Exception:
                proc.kill()
            stopped += 1
        running_processes.pop(key, None)

    bot.answer_callback_query(call.id, f"{stopped}টি বট বন্ধ করা হয়েছে।")
    bot.send_message(
        call.message.chat.id,
        f"🛑 অ্যাডমিন অ্যাকশন: মোট **{stopped}**টি চলমান বট বন্ধ করা হয়েছে।",
        parse_mode="Markdown",
    )


@bot.message_handler(commands=["addplan"])
def add_new_plan(message):
    if not is_admin(message):
        return
    try:
        raw = message.text.split(None, 1)[1]
        parts = [p.strip() for p in raw.split("|")]
        name = parts[0]
        price = float(parts[1])
        limit = int(parts[2])
        days = int(parts[3])
        dur_sec = float(days) * 86400.0
        dur_label = _format_duration_label(dur_sec, days)
        key = re.sub(r"[^a-z0-9_]+", "_", name.lower()).strip("_") or f"plan_{int(time.time())}"

        with db_lock:
            conn = get_conn()
            cur = conn.cursor()
            cur.execute(
                """
                INSERT INTO plans (plan_key, name, price, file_limit, ram_mb, days, duration_seconds, duration_label)
                VALUES (?, ?, ?, ?, 256, ?, ?, ?)
                ON CONFLICT(plan_key) DO UPDATE SET
                    name = excluded.name,
                    price = excluded.price,
                    file_limit = excluded.file_limit,
                    days = excluded.days,
                    duration_seconds = excluded.duration_seconds,
                    duration_label = excluded.duration_label
                """,
                (key, name, price, limit, days, dur_sec, dur_label),
            )
            conn.commit()
            conn.close()

        bot.send_message(
            message.chat.id,
            f"✅ প্ল্যান **{name}** (`{key}`) সংরক্ষণ করা হয়েছে।",
            parse_mode="Markdown",
        )
    except Exception:
        bot.send_message(
            message.chat.id,
            "❌ ফরম্যাট ভুল! লিখুন:\n`/addplan Pro Plan | 5 | 10 | 30`",
            parse_mode="Markdown",
        )


@bot.message_handler(commands=["delplan"])
def delete_plan_cmd(message):
    if not is_admin(message):
        return
    parts = message.text.split(None, 1)
    if len(parts) < 2 or not parts[1].strip():
        bot.send_message(
            message.chat.id, "❌ লিখুন: `/delplan plan_key`", parse_mode="Markdown"
        )
        return
    key = parts[1].strip()
    with db_lock:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("DELETE FROM plans WHERE plan_key = ?", (key,))
        deleted = cur.rowcount
        conn.commit()
        conn.close()
    if deleted:
        bot.send_message(
            message.chat.id, f"🗑 `{key}` প্ল্যান ডিলিট করা হয়েছে।", parse_mode="Markdown"
        )
    else:
        bot.send_message(
            message.chat.id, f"⚠️ `{key}` নামের কোনো প্ল্যান পাওয়া যায়নি।", parse_mode="Markdown"
        )


@bot.message_handler(commands=["grantplan"])
def grant_plan_cmd(message):
    if not is_admin(message):
        return
    try:
        raw = message.text.split(None, 1)[1]
        parts = [p.strip() for p in raw.split("|")]
        uid = parts[0]
        plan_name = parts[1]
        limit = int(parts[2])
        days = int(parts[3])
        apply_plan_to_user(uid, plan_name, limit, 256, days)
        bot.send_message(
            message.chat.id,
            f"✅ ইউজার `{uid}`-কে **{plan_name}** ({limit} বট, {days} দিন) দেওয়া হয়েছে।",
            parse_mode="Markdown",
        )
        try:
            bot.send_message(
                int(uid),
                f"🎉 অ্যাডমিন আপনাকে **{plan_name}** প্ল্যান ({days} দিন) প্রদান করেছেন।",
                parse_mode="Markdown",
            )
        except Exception:
            pass
    except Exception:
        bot.send_message(
            message.chat.id,
            "❌ ফরম্যাট ভুল! লিখুন:\n`/grantplan 123456789 | VIP Plan | 5 | 30`",
            parse_mode="Markdown",
        )


@bot.message_handler(commands=["extend"])
def extend_plan_cmd(message):
    if not is_admin(message):
        return
    try:
        raw = message.text.split(None, 1)[1]
        parts = [p.strip() for p in raw.split("|")]
        uid = parts[0]
        days = int(parts[1])
        ok = extend_user_days(uid, days)
        if ok:
            bot.send_message(
                message.chat.id,
                f"✅ ইউজার `{uid}`-এর প্ল্যানের মেয়াদ **{days}** দিন বাড়ানো হয়েছে।",
                parse_mode="Markdown",
            )
        else:
            bot.send_message(
                message.chat.id, f"⚠️ `{uid}` ইউজারটি ডাটাবেজে পাওয়া যায়নি।"
            )
    except Exception:
        bot.send_message(
            message.chat.id,
            "❌ ফরম্যাট ভুল! লিখুন:\n`/extend 123456789 | 15`",
            parse_mode="Markdown",
        )


@bot.message_handler(commands=["ban", "unban"])
def ban_unban_cmd(message):
    if not is_admin(message):
        return
    cmd = message.text.split()[0].lstrip("/").lower()
    parts = message.text.split(None, 1)
    if len(parts) < 2 or not parts[1].strip().isdigit():
        bot.send_message(
            message.chat.id,
            f"❌ সঠিক ইউজার আইডি দিন: `/{cmd} 123456789`",
            parse_mode="Markdown",
        )
        return
    uid = parts[1].strip()
    is_ban = cmd == "ban"
    set_user_ban(uid, is_ban)
    bot.send_message(
        message.chat.id,
        f"{'🚫 ব্যান করা হয়েছে' if is_ban else '✅ আনব্যান করা হয়েছে'}: `{uid}`",
        parse_mode="Markdown",
    )


def start_polling_safely():
    try:
        bot.remove_webhook()
    except Exception:
        pass

    while True:
        try:
            print("বট চালু হয়েছে...")
            bot.infinity_polling(
                skip_pending=True,
                timeout=20,
                long_polling_timeout=15,
            )
        except Exception as e:
            err_str = str(e)
            print(f"Polling error: {err_str}")
            if "409" in err_str or "Conflict" in err_str:
                try:
                    bot.remove_webhook()
                except Exception:
                    pass
                time.sleep(6)
            else:
                time.sleep(4)


init_db()
threading.Thread(target=run_web_server, daemon=True).start()
threading.Thread(target=expiry_monitor_loop, daemon=True).start()
start_polling_safely()
