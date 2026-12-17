import json
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time
import urllib.request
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

# রেফারেল ও ওয়ালেট কনফিগারেশন
REFERRAL_START_BONUS = 0.0
REFERRAL_PAID_BONUS = float(os.environ.get("REFERRAL_PAID_BONUS", "10.0"))
MIN_DEPOSIT_AMOUNT = 1.0  # সর্বনিম্ন ১ টাকা থেকে আনলিমিটেড

# ফাইল আপলোড সাইজ লিমিট (MB) ও সাব-বট অটো-রিস্টার্ট সীমা
MAX_FILE_SIZE_MB = float(os.environ.get("MAX_FILE_SIZE_MB", "5.0"))
MAX_FILE_SIZE_BYTES = int(MAX_FILE_SIZE_MB * 1024 * 1024)
MAX_AUTO_RESTARTS = int(os.environ.get("MAX_AUTO_RESTARTS", "5"))
RESTART_WINDOW_SECONDS = int(os.environ.get("RESTART_WINDOW_SECONDS", "600"))

# সেলফ-পিং ও অটো-রিকভারি কনফিগারেশন
SELF_PING_INTERVAL = int(os.environ.get("SELF_PING_INTERVAL", "240"))  # প্রতি ৪ মিনিটে পিং
SELF_PING_URL = os.environ.get("SELF_PING_URL", "").strip()
AUTO_RESTART_BOTS = os.environ.get("AUTO_RESTART_BOTS", "1").strip() == "1"

# পারসিস্টেন্ট ডিস্ক থাকলে (যেমন: /var/data) STORAGE_DIR ও DB_PATH সেখানে দিলে রিস্টার্টে ডেটা সুরক্ষিত থাকে
BASE_STORAGE_DIR = os.environ.get("STORAGE_DIR", ".").strip() or "."
os.makedirs(BASE_STORAGE_DIR, exist_ok=True)

UPLOAD_DIR = os.path.join(BASE_STORAGE_DIR, "hosted_bots")
LOG_DIR = os.path.join(BASE_STORAGE_DIR, "bot_logs")
BACKUP_DIR = os.path.join(BASE_STORAGE_DIR, "backups")
DB_FILE = os.environ.get(
    "DB_PATH", os.path.join(BASE_STORAGE_DIR, "bot_hosting.db")
).strip()

os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(LOG_DIR, exist_ok=True)
os.makedirs(BACKUP_DIR, exist_ok=True)
if os.path.dirname(DB_FILE):
    os.makedirs(os.path.dirname(DB_FILE), exist_ok=True)

# মেয়াদ চেক করার ইন্টারভাল (সেকেন্ডে) ও ২৪ ঘণ্টা আগে সতর্কবার্তা
EXPIRY_CHECK_INTERVAL = int(os.environ.get("EXPIRY_CHECK_INTERVAL", "60"))
WARN_BEFORE_SECONDS = 24 * 3600

DEFAULT_PAYMENT_NUMBERS = {
    "bkash": "01XXXXXXXXX",
    "nagad": "01XXXXXXXXX",
    "rocket": "01XXXXXXXXX",
}

PAYMENT_INFO = (
    "💳 **পেমেন্ট মাধ্যমসমূহ:**\n"
    "• **bKash / Nagad / Rocket (Send Money):** `01XXXXXXXXX` (Personal)\n"
    "• **Binance Pay ID:** `YOUR_BINANCE_UID`\n\n"
    "পেমেন্ট করার পর **Transaction ID** অথবা **যে বিকাশ/নগদ/রকেট নম্বর থেকে টাকা পাঠিয়েছেন তার শেষ ৩-৪টি ডিজিট** পাঠান (যেমন: `4829` অথবা `TXN987654`)।\n"
    "📸 চাইলে **টাকা পাঠানোর স্ক্রিনশট** (ক্যাপশনে নম্বর/TxID সহ বা স্ক্রিনশট একাই) পাঠাতে পারেন।"
)
# ==============================================================================

bot = telebot.TeleBot(BOT_TOKEN)
db_lock = threading.Lock()
running_processes = {}
restart_history = {}  # {process_key: [timestamp1, timestamp2, ...]}
ram_warned_bots = set()
BOT_USERNAME_CACHE = None

DEFAULT_PLANS_DATA = [
    # (plan_key, name, price, file_limit, ram_mb, days, duration_seconds, duration_label)
    ("free_1h", "ফ্রি ট্রায়াল", 0.0, 1, 128, 1, 3600, "১ ঘণ্টা"),
    ("month_1", "১ মাস প্ল্যান", 250.0, 1, 256, 30, 30 * 86400, "৩০ দিন (১ মাস)"),
    ("month_2", "২ মাস প্ল্যান", 450.0, 1, 256, 60, 60 * 86400, "৬০ দিন (২ মাস)"),
    ("month_3", "৩ মাস প্ল্যান", 600.0, 1, 512, 90, 90 * 86400, "৯০ দিন (৩ মাস)"),
]

PAYMENT_METHODS = {
    "bkash": "বিকাশ (bKash)",
    "nagad": "নগদ (Nagad)",
    "rocket": "রকেট (Rocket)",
    "wallet": "ওয়ালেট (Wallet)",
}


def get_bot_username():
    global BOT_USERNAME_CACHE
    if BOT_USERNAME_CACHE:
        return BOT_USERNAME_CACHE
    try:
        me = bot.get_me()
        if me and me.username:
            BOT_USERNAME_CACHE = me.username
            return BOT_USERNAME_CACHE
    except Exception:
        pass
    return "YourBotUsername"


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


def _format_bdt(amount):
    val = float(amount or 0)
    return f"৳{int(val)}" if val.is_integer() else f"৳{val:.2f}"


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
                files_json TEXT DEFAULT '[]',
                wallet_balance REAL DEFAULT 0.0,
                referred_by TEXT DEFAULT '',
                referral_count INTEGER DEFAULT 0,
                referral_bonus_given INTEGER DEFAULT 0,
                paid_ref_bonus_given INTEGER DEFAULT 0,
                free_trial_used INTEGER DEFAULT 0
            )
            """)
        _ensure_column(cur, "users", "warned_24h", "INTEGER DEFAULT 0")
        _ensure_column(cur, "users", "expired_notified", "INTEGER DEFAULT 0")
        _ensure_column(cur, "users", "wallet_balance", "REAL DEFAULT 0.0")
        _ensure_column(cur, "users", "referred_by", "TEXT DEFAULT ''")
        _ensure_column(cur, "users", "referral_count", "INTEGER DEFAULT 0")
        _ensure_column(cur, "users", "referral_bonus_given", "INTEGER DEFAULT 0")
        _ensure_column(cur, "users", "paid_ref_bonus_given", "INTEGER DEFAULT 0")
        _ensure_column(cur, "users", "free_trial_used", "INTEGER DEFAULT 0")

        # প্রতিটি কেনা প্ল্যানের আলাদা স্লট ট্র্যাক করার টেবিল (আগের প্ল্যান/বট ও নতুন প্ল্যান/বট আলাদা রাখতে)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS user_plan_slots (
                slot_id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                plan_key TEXT NOT NULL,
                plan_name TEXT NOT NULL,
                file_limit INTEGER DEFAULT 1,
                ram_mb INTEGER DEFAULT 256,
                expiry REAL NOT NULL,
                is_free INTEGER DEFAULT 0,
                assigned_file TEXT DEFAULT ''
            )
            """)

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
                photo_file_id TEXT DEFAULT '',
                payment_method TEXT DEFAULT 'bkash',
                req_type TEXT DEFAULT 'plan',
                deposit_amount REAL DEFAULT 0.0
            )
            """)
        _ensure_column(
            cur, "pending_payments", "photo_file_id", "TEXT DEFAULT ''"
        )
        _ensure_column(
            cur, "pending_payments", "payment_method", "TEXT DEFAULT 'bkash'"
        )
        _ensure_column(
            cur, "pending_payments", "req_type", "TEXT DEFAULT 'plan'"
        )
        _ensure_column(
            cur, "pending_payments", "deposit_amount", "REAL DEFAULT 0.0"
        )

        cur.execute("""
            CREATE TABLE IF NOT EXISTS payment_settings (
                method_key TEXT PRIMARY KEY,
                number_value TEXT NOT NULL
            )
            """)
        cur.executemany(
            """
            INSERT OR IGNORE INTO payment_settings (method_key, number_value)
            VALUES (?, ?)
            """,
            list(DEFAULT_PAYMENT_NUMBERS.items()),
        )

        cur.executemany(
            """
            INSERT OR IGNORE INTO plans
                (plan_key, name, price, file_limit, ram_mb, days, duration_seconds, duration_label)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            DEFAULT_PLANS_DATA,
        )

        # ১, ২ ও ৩ মাস প্ল্যানের লিমিট ১টি করে নিশ্চিত করা (প্রতিটি প্ল্যানে ১টি বট)
        cur.execute(
            """
            UPDATE plans
            SET file_limit = 1
            WHERE plan_key IN ('month_1', 'month_2', 'month_3', 'free_1h')
            """
        )

        conn.commit()
        conn.close()


def cleanup_expired_slots_and_sync_limits():
    """মেয়াদ শেষ হয়ে যাওয়া প্ল্যান স্লট ডাটাবেজ থেকে পরিষ্কার করে এবং ইউজারের স্লট-ভিত্তিক লিমিট সিঙ্ক করে।"""
    now = time.time()
    with db_lock:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("DELETE FROM user_plan_slots WHERE expiry <= ?", (now,))
        cur.execute("SELECT user_id FROM users")
        user_ids = [str(r["user_id"]) for r in cur.fetchall()]
        for uid in user_ids:
            if uid.isdigit() and is_admin_id(int(uid)):
                continue
            cur.execute(
                "SELECT COALESCE(SUM(file_limit), 0) AS cnt FROM user_plan_slots WHERE user_id = ? AND expiry > ?",
                (uid, now),
            )
            active_lim = int(cur.fetchone()["cnt"] or 0)
            cur.execute(
                "UPDATE users SET file_limit = ? WHERE user_id = ?",
                (active_lim, uid),
            )
        conn.commit()
        conn.close()


def create_system_backup():
    """ডাটাবেজ ও বট ফাইলের ব্যাকআপ তৈরি করে ব্যাকআপ ফাইলের নাম ফেরত দেয়।"""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    backup_sub = os.path.join(BACKUP_DIR, f"backup_{stamp}")
    os.makedirs(backup_sub, exist_ok=True)

    if os.path.exists(DB_FILE):
        try:
            src_conn = sqlite3.connect(DB_FILE)
            dst_conn = sqlite3.connect(os.path.join(backup_sub, "bot_hosting.db"))
            src_conn.backup(dst_conn)
            dst_conn.close()
            src_conn.close()
        except Exception:
            shutil.copy2(DB_FILE, os.path.join(backup_sub, "bot_hosting.db"))

    if os.path.exists(UPLOAD_DIR):
        try:
            shutil.copytree(UPLOAD_DIR, os.path.join(backup_sub, "hosted_bots"), dirs_exist_ok=True)
        except Exception:
            pass

    archive_base = os.path.join(BACKUP_DIR, f"backup_{stamp}")
    archive_path = shutil.make_archive(archive_base, "zip", backup_sub)
    shutil.rmtree(backup_sub, ignore_errors=True)
    return os.path.basename(archive_path)


def clear_old_logs():
    """পুরনো সব .log ফাইল পরিষ্কার করে মুছে ফেলা ফাইলের সংখ্যা ফেরত দেয়।"""
    if not os.path.exists(LOG_DIR):
        return 0
    removed = 0
    for fname in os.listdir(LOG_DIR):
        if fname.endswith(".log"):
            fpath = os.path.join(LOG_DIR, fname)
            try:
                os.remove(fpath)
                removed += 1
            except Exception:
                pass
    return removed


def check_sub_bots_ram_limits():
    """চলমান সাব-বটগুলোর RAM ব্যবহার পরীক্ষা করে নির্ধারিত সীমা ছাড়ালে লগে সতর্কবার্তা লিখে।"""
    if not HAS_PSUTIL:
        return
    with db_lock:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT user_id, ram_mb FROM users")
        user_ram_map = {str(r["user_id"]): int(r["ram_mb"] or 256) for r in cur.fetchall()}
        conn.close()

    for pkey, proc in list(running_processes.items()):
        if not proc or proc.poll() is not None:
            ram_warned_bots.discard(pkey)
            continue
        uid = pkey.split("_", 1)[0]
        allowed_ram = user_ram_map.get(uid, 256)
        try:
            used_ram = psutil.Process(proc.pid).memory_info().rss / (1024 * 1024)
            if used_ram > allowed_ram and pkey not in ram_warned_bots:
                ram_warned_bots.add(pkey)
                log_path = os.path.join(LOG_DIR, f"{pkey}.log")
                with open(log_path, "a", encoding="utf-8") as lf:
                    lf.write(
                        f"\n[RAM Warning] {time.strftime('%Y-%m-%d %H:%M:%S')}: "
                        f"Using {used_ram:.1f} MB (limit: {allowed_ram} MB).\n"
                    )
        except Exception:
            pass


def get_payment_numbers():
    nums = dict(DEFAULT_PAYMENT_NUMBERS)
    with db_lock:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT method_key, number_value FROM payment_settings")
        for row in cur.fetchall():
            if row["method_key"] in nums and (row["number_value"] or "").strip():
                nums[row["method_key"]] = row["number_value"].strip()
        conn.close()
    return nums


def set_payment_number(method_key, number_value):
    clean_num = (number_value or "").strip()
    if method_key not in {"bkash", "nagad", "rocket"} or not clean_num:
        return False
    with db_lock:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO payment_settings (method_key, number_value)
            VALUES (?, ?)
            ON CONFLICT(method_key) DO UPDATE SET number_value = excluded.number_value
            """,
            (method_key, clean_num),
        )
        conn.commit()
        conn.close()
    return True


def _row_to_user_dict(row):
    try:
        files = json.loads(row["files_json"] or "[]")
    except Exception:
        files = []
    keys = set(row.keys())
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
        "wallet_balance": float(row["wallet_balance"]) if "wallet_balance" in keys and row["wallet_balance"] is not None else 0.0,
        "referred_by": (row["referred_by"] or "") if "referred_by" in keys else "",
        "referral_count": int(row["referral_count"] or 0) if "referral_count" in keys else 0,
        "referral_bonus_given": bool(row["referral_bonus_given"]) if "referral_bonus_given" in keys else False,
        "paid_ref_bonus_given": bool(row["paid_ref_bonus_given"]) if "paid_ref_bonus_given" in keys else False,
        "free_trial_used": bool(row["free_trial_used"]) if "free_trial_used" in keys else False,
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


def _extract_referrer_id(message, raw_user_id):
    text = (message.text or "").strip()
    parts = text.split(maxsplit=1)
    if len(parts) < 2:
        return ""
    payload = parts[1].strip()
    ref_id = ""
    if payload.startswith("ref_"):
        ref_id = payload[4:].strip()
    elif payload.isdigit():
        ref_id = payload
    if not ref_id or not ref_id.isdigit() or ref_id == str(raw_user_id):
        return ""
    return ref_id


def ensure_user(message):
    user_id = str(message.from_user.id)
    uname = message.from_user.username or ""
    admin_flag = is_admin(message)
    ref_candidate = _extract_referrer_id(message, user_id)

    ref_owner_to_notify = ""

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

            valid_ref = ""
            init_wallet = 0.0
            bonus_given_flag = 0

            if ref_candidate and not admin_flag:
                cur.execute("SELECT user_id FROM users WHERE user_id = ?", (ref_candidate,))
                if cur.fetchone() is not None:
                    valid_ref = ref_candidate
                    ref_owner_to_notify = valid_ref

            cur.execute(
                """
                INSERT INTO users (
                    user_id, username, plan, file_limit, ram_mb, expiry,
                    banned, warned_24h, expired_notified, files_json,
                    wallet_balance, referred_by, referral_count,
                    referral_bonus_given, paid_ref_bonus_given, free_trial_used
                )
                VALUES (?, ?, ?, ?, ?, ?, 0, 0, 0, '[]', ?, ?, 0, ?, 0, 0)
                """,
                (
                    user_id,
                    uname,
                    plan,
                    limit_val,
                    ram_val,
                    expiry_val,
                    init_wallet,
                    valid_ref,
                    bonus_given_flag,
                ),
            )
            if valid_ref:
                cur.execute(
                    "UPDATE users SET referral_count = COALESCE(referral_count, 0) + 1 WHERE user_id = ?",
                    (valid_ref,),
                )
            conn.commit()
            cur.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
            row = cur.fetchone()
        else:
            existing_ref = (row["referred_by"] or "").strip() if "referred_by" in row.keys() else ""
            updated = False

            if uname and uname != (row["username"] or ""):
                cur.execute(
                    "UPDATE users SET username = ? WHERE user_id = ?",
                    (uname, user_id),
                )
                updated = True

            if not existing_ref and ref_candidate and not admin_flag:
                cur.execute("SELECT user_id FROM users WHERE user_id = ?", (ref_candidate,))
                if cur.fetchone() is not None:
                    cur.execute(
                        """
                        UPDATE users
                        SET referred_by = ?
                        WHERE user_id = ?
                        """,
                        (ref_candidate, user_id),
                    )
                    cur.execute(
                        "UPDATE users SET referral_count = COALESCE(referral_count, 0) + 1 WHERE user_id = ?",
                        (ref_candidate,),
                    )
                    ref_owner_to_notify = ref_candidate
                    updated = True

            if updated:
                conn.commit()
                cur.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
                row = cur.fetchone()

        conn.close()
        user_dict = _row_to_user_dict(row)

    if ref_owner_to_notify:
        try:
            bot.send_message(
                int(ref_owner_to_notify),
                f"🎉 আপনার রেফারেল লিংক ব্যবহার করে নতুন একজন ইউজার (`{user_id}`) বটে জয়েন করেছেন!",
                parse_mode="Markdown",
            )
        except Exception:
            pass

    return user_dict


def get_user_record(user_id_str):
    with db_lock:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT * FROM users WHERE user_id = ?", (str(user_id_str),))
        row = cur.fetchone()
        conn.close()
        return _row_to_user_dict(row) if row else None


def get_active_plan_slots(user_id_str):
    now = time.time()
    with db_lock:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute(
            """
            SELECT * FROM user_plan_slots
            WHERE user_id = ? AND expiry > ?
            ORDER BY slot_id ASC
            """,
            (str(user_id_str), now),
        )
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()
    return rows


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
    user_id_str,
    plan_name,
    file_limit,
    ram_mb,
    days,
    duration_seconds=None,
    is_free_trial=False,
    is_paid_purchase=False,
    plan_key="custom",
):
    uid = str(user_id_str)
    now = time.time()
    dur_sec = (
        float(duration_seconds)
        if duration_seconds is not None and float(duration_seconds) > 0
        else float(days) * 86400.0
    )
    # প্রতিটি প্ল্যান দিয়ে ১টি বট চালানোর নিয়ম নিশ্চিত করা
    slot_bot_limit = 1 if plan_key in {"free_1h", "month_1", "month_2", "month_3"} else max(1, int(file_limit or 1))
    new_slot_expiry = now + dur_sec

    referrer_to_reward = ""
    paid_bonus_amount = 0.0

    with db_lock:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT * FROM users WHERE user_id = ?", (uid,))
        row = cur.fetchone()
        current_expiry = float(row["expiry"] or 0) if row else 0.0
        max_expiry = max(current_expiry, new_slot_expiry)
        new_warned = 0 if (max_expiry - now) > WARN_BEFORE_SECONDS else 1
        free_used_val = 1 if (is_free_trial or (row and row["free_trial_used"])) else 0

        if row is None:
            cur.execute(
                """
                INSERT INTO users (
                    user_id, username, plan, file_limit, ram_mb, expiry,
                    banned, warned_24h, expired_notified, files_json,
                    wallet_balance, referred_by, referral_count,
                    referral_bonus_given, paid_ref_bonus_given, free_trial_used
                )
                VALUES (?, '', ?, ?, ?, ?, 0, ?, 0, '[]', 0.0, '', 0, 0, 0, ?)
                """,
                (
                    uid,
                    plan_name,
                    slot_bot_limit,
                    int(ram_mb),
                    max_expiry,
                    new_warned,
                    free_used_val,
                ),
            )
        else:
            cur.execute(
                "SELECT COALESCE(SUM(file_limit), 0) AS total_lim FROM user_plan_slots WHERE user_id = ? AND expiry > ?",
                (uid, now),
            )
            prev_active_slots_lim = int(cur.fetchone()["total_lim"] or 0)
            prev_ram = int(row["ram_mb"] or 128)
            new_limit = prev_active_slots_lim + slot_bot_limit
            new_ram = max(prev_ram, int(ram_mb))
            cur.execute(
                """
                UPDATE users
                SET plan = ?, file_limit = ?, ram_mb = ?, expiry = ?,
                    warned_24h = ?, expired_notified = 0, free_trial_used = ?
                WHERE user_id = ?
                """,
                (
                    plan_name,
                    new_limit,
                    new_ram,
                    max_expiry,
                    new_warned,
                    free_used_val,
                    uid,
                ),
            )

        cur.execute(
            """
            INSERT INTO user_plan_slots
                (user_id, plan_key, plan_name, file_limit, ram_mb, expiry, is_free, assigned_file)
            VALUES (?, ?, ?, ?, ?, ?, ?, '')
            """,
            (
                uid,
                plan_key,
                plan_name,
                slot_bot_limit,
                int(ram_mb),
                new_slot_expiry,
                1 if is_free_trial else 0,
            ),
        )

        if is_paid_purchase:
            cur.execute("SELECT * FROM users WHERE user_id = ?", (uid,))
            u_after = cur.fetchone()
            ref_by = (u_after["referred_by"] or "").strip() if u_after and "referred_by" in u_after.keys() else ""
            already_paid_ref = bool(u_after["paid_ref_bonus_given"]) if u_after and "paid_ref_bonus_given" in u_after.keys() else False
            if ref_by and not already_paid_ref and ref_by != uid:
                cur.execute(
                    """
                    UPDATE users
                    SET wallet_balance = COALESCE(wallet_balance, 0) + ?
                    WHERE user_id = ?
                    """,
                    (REFERRAL_PAID_BONUS, ref_by),
                )
                cur.execute(
                    "UPDATE users SET paid_ref_bonus_given = 1 WHERE user_id = ?",
                    (uid,),
                )
                referrer_to_reward = ref_by
                paid_bonus_amount = REFERRAL_PAID_BONUS

        conn.commit()
        conn.close()

    if referrer_to_reward and paid_bonus_amount > 0:
        try:
            bot.send_message(
                int(referrer_to_reward),
                f"🎉 আপনার রেফার করা ইউজার (`{uid}`) পেইড প্ল্যান কিনেছেন! রেফারেল বোনাস হিসেবে আপনার ওয়ালেটে **{_format_bdt(paid_bonus_amount)}** যোগ হয়েছে।",
                parse_mode="Markdown",
            )
        except Exception:
            pass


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
        cur.execute(
            """
            UPDATE user_plan_slots
            SET expiry = expiry + ?
            WHERE user_id = ? AND expiry > ?
            """,
            (float(extra_days) * 86400.0, uid, now),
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
            lim_val = 1 if row["plan_key"] in {"free_1h", "month_1", "month_2", "month_3"} else int(row["file_limit"])
            plans[row["plan_key"]] = {
                "name": row["name"],
                "price": float(row["price"]),
                "limit": lim_val,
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
            "❌ অনুগ্রহ করে Transaction ID, বিকাশ/নগদ/রকেট নম্বরের শেষ ৩-৪টি ডিজিট অথবা টাকা পাঠানোর স্ক্রিনশট পাঠান।",
        )

    digits_only = re.sub(r"\D", "", cleaned)

    if re.fullmatch(r"\d{3,4}", cleaned):
        return (
            True,
            cleaned,
            f"নম্বরের শেষ {len(cleaned)} ডিজিট",
            "",
        )

    if re.fullmatch(r"01\d{9}", digits_only):
        return True, digits_only[-4:], "নম্বরের শেষ ৪ ডিজিট", ""

    if len(cleaned) >= 5:
        return True, cleaned, "Transaction ID", ""

    if has_photo:
        return True, cleaned, "স্ক্রিনশট + তথ্য", ""

    return (
        False,
        "",
        "",
        "❌ সঠিক Transaction ID (কমপক্ষে ৫ অক্ষর) অথবা নম্বরের শেষ ৩-৪টি ডিজিট (যেমন: `4829`) দিন।",
    )


def main_menu(message):
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    markup.add(
        types.KeyboardButton("📤 ফাইল আপলোড করুন"),
        types.KeyboardButton("📂 আমার ফাইলসমূহ"),
        types.KeyboardButton("💎 প্ল্যান কিনুন"),
        types.KeyboardButton("💰 অ্যাড ব্যালেন্স"),
        types.KeyboardButton("🎁 রেফারেল"),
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
            ram_warned_bots.discard(key)
            stopped_files.append(key[len(prefix) :])
    return stopped_files


def _can_auto_restart(process_key):
    """নির্দিষ্ট সময়ের মধ্যে সাব-বটটি বারবার ক্র্যাশ করছে কি না তা যাচাই করে।"""
    now = time.time()
    hist = [t for t in restart_history.get(process_key, []) if (now - t) <= RESTART_WINDOW_SECONDS]
    restart_history[process_key] = hist
    if len(hist) >= MAX_AUTO_RESTARTS:
        return False
    return True


def _record_auto_restart(process_key):
    now = time.time()
    hist = [t for t in restart_history.get(process_key, []) if (now - t) <= RESTART_WINDOW_SECONDS]
    hist.append(now)
    restart_history[process_key] = hist


def self_keepalive_loop():
    """বট যাতে সহজে আইডল/ঘুমন্ত না হয়ে পড়ে সেজন্য নির্দিষ্ট সময় পর পর নিজের ওয়েব এন্ডপয়েন্টে পিং করে।"""
    port = int(os.environ.get("PORT", 8080))
    target_url = SELF_PING_URL or f"http://127.0.0.1:{port}/"
    time.sleep(5)
    while True:
        try:
            req = urllib.request.Request(target_url, method="GET")
            with urllib.request.urlopen(req, timeout=8) as resp:
                _ = resp.status
        except Exception:
            pass
        time.sleep(max(30, SELF_PING_INTERVAL))


def auto_recover_active_bots(force_start_all=False):
    """অ্যাক্টিভ প্ল্যান স্লট থাকা বটগুলো কোনো কারণে বন্ধ বা ক্র্যাশ হয়ে গেলে অটোমেটিক আবার চালু করে।"""
    if not AUTO_RESTART_BOTS and not force_start_all:
        return 0
    now = time.time()
    with db_lock:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute(
            """
            SELECT s.user_id, s.assigned_file, u.username, u.banned
            FROM user_plan_slots s
            JOIN users u ON s.user_id = u.user_id
            WHERE s.expiry > ? AND s.assigned_file != '' AND COALESCE(u.banned, 0) = 0
            """,
            (now,),
        )
        active_rows = [dict(r) for r in cur.fetchall()]
        conn.close()

    started_now = 0
    for item in active_rows:
        uid = str(item["user_id"])
        fname = (item.get("assigned_file") or "").strip()
        if not fname:
            continue
        pkey = f"{uid}_{fname}"
        proc = running_processes.get(pkey)
        if proc is None or proc.poll() is not None:
            fpath = os.path.join(UPLOAD_DIR, uid, fname)
            if os.path.exists(fpath):
                log_path = os.path.join(LOG_DIR, f"{pkey}.log")
                if not force_start_all and not _can_auto_restart(pkey):
                    try:
                        with open(log_path, "a", encoding="utf-8") as lf:
                            lf.write(
                                f"\n[Auto-Restart Guard] {time.strftime('%Y-%m-%d %H:%M:%S')}: "
                                f"Max auto-restarts ({MAX_AUTO_RESTARTS}) reached within {RESTART_WINDOW_SECONDS}s. Paused to prevent loop.\n"
                            )
                    except Exception:
                        pass
                    continue
                try:
                    if force_start_all:
                        restart_history.pop(pkey, None)
                    else:
                        _record_auto_restart(pkey)
                    log_file = open(log_path, "a", encoding="utf-8")
                    log_file.write(
                        f"\n--- Auto-restarted at {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n"
                    )
                    log_file.flush()
                    new_proc = subprocess.Popen(
                        ["python", fpath],
                        stdout=log_file,
                        stderr=subprocess.STDOUT,
                        text=True,
                    )
                    running_processes[pkey] = new_proc
                    started_now += 1
                except Exception:
                    pass
    return started_now


def expiry_monitor_loop():
    """ব্যাকগ্রাউন্ডে ইউজারের প্ল্যান ও প্রতিটি প্ল্যান স্লটের মেয়াদ যাচাই করে, বন্ধ বট অটো চালু করে এবং মেয়াদ শেষ হলে বট বন্ধ করে।"""
    loop_counter = 0
    while True:
        try:
            now = time.time()
            loop_counter += 1
            cleanup_expired_slots_and_sync_limits()
            auto_recover_active_bots(force_start_all=False)
            check_sub_bots_ram_limits()

            # প্রতি ৩০ চক্রে (~৩০ মিনিটে) একটি অটো-ব্যাকআপ নেওয়া
            if loop_counter % 30 == 0:
                try:
                    create_system_backup()
                except Exception:
                    pass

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

                # মেয়াদোত্তীর্ণ কোনো নির্দিষ্ট প্ল্যান স্লটের বট থাকলে তা বন্ধ করা
                with db_lock:
                    conn = get_conn()
                    cur = conn.cursor()
                    cur.execute(
                        "SELECT * FROM user_plan_slots WHERE user_id = ? AND expiry <= ? AND assigned_file != ''",
                        (uid, now),
                    )
                    expired_slots = [dict(r) for r in cur.fetchall()]
                    conn.close()

                for sl in expired_slots:
                    fname = sl.get("assigned_file") or ""
                    pkey = f"{uid}_{fname}"
                    proc = running_processes.pop(pkey, None)
                    if proc and proc.poll() is None:
                        proc.terminate()
                        try:
                            proc.wait(timeout=2)
                        except Exception:
                            proc.kill()

                expiry = float(row["expiry"] or 0)
                warned_24h = bool(row["warned_24h"])
                expired_notified = bool(row["expired_notified"])
                plan_name = row["plan"] or "Free"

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


# ================= 💰 অ্যাড ব্যালেন্স (১ টাকা থেকে আনলিমিটেড) =================
@bot.message_handler(func=lambda m: m.text == "💰 অ্যাড ব্যালেন্স")
def add_balance_menu(message):
    if check_banned(message):
        return
    user = ensure_user(message)
    wallet_bal = float(user.get("wallet_balance", 0.0))

    markup = types.InlineKeyboardMarkup(row_width=3)
    markup.add(
        types.InlineKeyboardButton("📲 বিকাশ", callback_data="deposit_method|bkash"),
        types.InlineKeyboardButton("📲 নগদ", callback_data="deposit_method|nagad"),
        types.InlineKeyboardButton("📲 রকেট", callback_data="deposit_method|rocket"),
    )
    text = (
        f"💰 **ওয়ালেট ব্যালেন্স অ্যাড করুন**\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"• বর্তমান ব্যালেন্স: **{_format_bdt(wallet_bal)}**\n"
        f"• সর্বনিম্ন ডিপোজিট: **৳১** (১ টাকা থেকে আনলিমিটেড টাকা অ্যাড করতে পারবেন)\n\n"
        f"নিচ থেকে পেমেন্ট মাধ্যম নির্বাচন করুন:"
    )
    bot.send_message(
        message.chat.id, text, parse_mode="Markdown", reply_markup=markup
    )


@bot.callback_query_handler(func=lambda call: call.data.startswith("deposit_method|"))
def select_deposit_method(call):
    method_key = call.data.split("|", 1)[1]
    if method_key not in {"bkash", "nagad", "rocket"}:
        bot.answer_callback_query(call.id, "সঠিক মাধ্যম নির্বাচন করুন।")
        return

    method_label = PAYMENT_METHODS.get(method_key, method_key)
    bot.answer_callback_query(call.id)
    msg = bot.send_message(
        call.message.chat.id,
        f"💵 **{method_label}**-এর মাধ্যমে আপনার ওয়ালেটে কত টাকা অ্যাড করতে চান তা লিখুন (সর্বনিম্ন `1` টাকা থেকে আনলিমিটেড, যেমন: `1`, `50`, `250`, `1000`):",
        parse_mode="Markdown",
    )
    bot.register_next_step_handler(msg, enter_deposit_amount, method_key)


def enter_deposit_amount(message, method_key):
    if check_banned(message):
        return
    raw_txt = (message.text or "").strip()
    try:
        amount = float(raw_txt)
    except ValueError:
        bot.send_message(
            message.chat.id,
            "❌ সঠিক টাকার পরিমাণ সংখ্যায় লিখুন (যেমন: `1` বা `100`)। আবার **'💰 অ্যাড ব্যালেন্স'** বাটনে চাপুন।",
            parse_mode="Markdown",
        )
        return

    if amount < MIN_DEPOSIT_AMOUNT:
        bot.send_message(
            message.chat.id,
            "❌ সর্বনিম্ন **৳১** (১ টাকা) অ্যাড করতে হবে। আবার **'💰 অ্যাড ব্যালেন্স'** বাটনে চাপুন।",
            parse_mode="Markdown",
        )
        return

    pay_nums = get_payment_numbers()
    selected_num = pay_nums.get(method_key, "01XXXXXXXXX")
    method_label = PAYMENT_METHODS.get(method_key, method_key)
    amount_txt = _format_bdt(amount)

    text = (
        f"💳 **ওয়ালেট ডিপোজিট ({method_label})**\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"📞 নম্বর (Send Money / Personal): `{selected_num}`\n"
        f"💰 টাকার পরিমাণ: **{amount_txt}**\n\n"
        f"উপরের নম্বরে **{amount_txt}** পাঠানোর পর **Transaction ID** অথবা **যে বিকাশ/নগদ/রকেট নম্বর থেকে টাকা পাঠিয়েছেন তার শেষ ৩-৪টি ডিজিট** লিখুন (যেমন: `4829` বা `TXN987654`)।\n"
        f"📸 চাইলে **টাকা পাঠানোর স্ক্রিনশট**ও পাঠাতে পারেন।"
    )
    msg = bot.send_message(message.chat.id, text, parse_mode="Markdown")
    bot.register_next_step_handler(msg, submit_deposit_proof, method_key, amount)


def submit_deposit_proof(message, payment_method, amount):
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
    amount_val = float(amount)
    amount_txt = _format_bdt(amount_val)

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

        cur.execute(
            "SELECT 1 FROM pending_payments WHERE user_id = ? AND txid = ? AND req_type = 'deposit'",
            (user_id, proof_value),
        )
        if cur.fetchone():
            conn.close()
            bot.send_message(
                message.chat.id,
                "⚠️ এই ডিপোজিট রিকোয়েস্টটি ইতিমধ্যে পেন্ডিং অবস্থায় আছে। অ্যাডমিন অনুমোদনের জন্য অপেক্ষা করুন।",
            )
            return

        req_id = f"dep_{user_id}_{int(time.time())}"
        cur.execute(
            """
            INSERT INTO pending_payments
                (req_id, user_id, username, plan_key, txid, proof_type, photo_file_id, payment_method, req_type, deposit_amount)
            VALUES (?, ?, ?, 'wallet_deposit', ?, ?, ?, ?, 'deposit', ?)
            """,
            (
                req_id,
                user_id,
                uname,
                proof_value,
                proof_type,
                photo_file_id,
                payment_method,
                amount_val,
            ),
        )
        conn.commit()
        conn.close()

    method_label = PAYMENT_METHODS.get(payment_method, payment_method)
    bot.send_message(
        message.chat.id,
        f"✅ আপনার ওয়ালেট ডিপোজিট রিকোয়েস্ট (**{amount_txt}** | **{method_label}** | {proof_type}: `{proof_value}`) অ্যাডমিনের কাছে পাঠানো হয়েছে। অনুমোদন পেলেই আপনার ওয়ালেটে টাকা যোগ হয়ে যাবে।",
        parse_mode="Markdown",
    )

    admin_msg = (
        f"💰 **নতুন ওয়ালেট ডিপোজিট রিকোয়েস্ট**\n"
        f"👤 ইউজার: `{user_id}` (@{message.from_user.username or 'N/A'})\n"
        f"💵 টাকার পরিমাণ: **{amount_txt}**\n"
        f"💳 মাধ্যম: **{method_label}**\n"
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
# =========================================================================


@bot.message_handler(func=lambda m: m.text == "🎁 রেফারেল")
def referral_info(message):
    if check_banned(message):
        return
    user_id = str(message.from_user.id)
    user = ensure_user(message)
    bot_uname = get_bot_username()
    ref_link = f"https://t.me/{bot_uname}?start=ref_{user_id}"

    text = (
        f"🎁 **রেফারেল ও ওয়ালেট সিস্টেম**\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"• আপনার রেফারেল লিংক ব্যবহার করে কেউ জয়েন করলে নতুন ইউজার কোনো টাকা পাবেন না।\n"
        f"• রেফার করা ব্যক্তি পেইড প্ল্যান কিনলে আপনি পাবেন **{_format_bdt(REFERRAL_PAID_BONUS)}** বোনাস!\n\n"
        f"👥 মোট রেফার: **{user.get('referral_count', 0)} জন**\n"
        f"💰 বর্তমান ওয়ালেট ব্যালেন্স: **{_format_bdt(user.get('wallet_balance', 0.0))}**\n\n"
        f"🔗 **আপনার রেফারেল লিংক:**\n`{ref_link}`"
    )
    bot.send_message(message.chat.id, text, parse_mode="Markdown")


@bot.message_handler(func=lambda m: m.text == "👤 প্রোফাইল")
def profile(message):
    if check_banned(message):
        return
    user_id = str(message.from_user.id)
    user = ensure_user(message)
    slots = get_active_plan_slots(user_id)

    active = is_admin(message) or len(slots) > 0 or user.get("expiry", 0) > time.time()
    status = "✅ অ্যাক্টিভ" if active else "❌ মেয়াদ শেষ / প্ল্যান নেই"

    if is_admin(message):
        expiry_txt = "আনলিমিটেড"
    elif slots:
        max_slot_exp = max(float(s.get("expiry", 0)) for s in slots)
        expiry_txt = _format_remaining_time(max_slot_exp - time.time())
    elif user.get("expiry", 0) > time.time():
        expiry_txt = _format_remaining_time(user["expiry"] - time.time())
    else:
        expiry_txt = "নেই"

    effective_limit = 9999 if is_admin(message) else len(slots)

    slots_lines = ""
    if slots:
        slots_lines = "\n📦 **অ্যাক্টিভ প্ল্যান স্লটসমূহ:**\n"
        for idx, s in enumerate(slots, 1):
            rem_txt = _format_remaining_time(float(s["expiry"]) - time.time())
            bot_txt = s.get("assigned_file") or "খালি স্লট (১টি বট)"
            slots_lines += f"  {idx}. **{s['plan_name']}** — {rem_txt} | বট: `{bot_txt}`\n"

    text = (
        f"👤 **আপনার প্রোফাইল তথ্য**\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🆔 ইউজার আইডি: `{user_id}`\n"
        f"📦 সর্বশেষ প্ল্যান: **{user.get('plan', 'Free')}**\n"
        f"📊 স্ট্যাটাস: {status}\n"
        f"⏳ সর্বোচ্চ মেয়াদ: **{expiry_txt}**\n"
        f"💰 ওয়ালেট ব্যালেন্স: **{_format_bdt(user.get('wallet_balance', 0.0))}**\n"
        f"👥 মোট রেফার: **{user.get('referral_count', 0)} জন**\n"
        f"📁 ফাইল/বট লিমিট: {len(user.get('files', []))} / {effective_limit} টি\n"
        f"💾 RAM লিমিট: {user.get('ram_mb', 128)} MB"
        f"{slots_lines}"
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
    user_id = str(message.from_user.id)
    user = ensure_user(message)

    if not is_admin(message):
        active_slots = get_active_plan_slots(user_id)
        if not active_slots and user.get("expiry", 0) < time.time():
            stop_user_bots(user_id)
            bot.send_message(
                message.chat.id,
                "❌ আপনার কোনো অ্যাক্টিভ প্ল্যান নেই বা মেয়াদ শেষ হয়ে গেছে! প্রথমে **'💎 প্ল্যান কিনুন'** থেকে একটি প্ল্যান নিন।",
                parse_mode="Markdown",
            )
            return

        free_slots = [s for s in active_slots if not (s.get("assigned_file") or "").strip()]
        existing_files = list(user.get("files", []))
        if not free_slots:
            if existing_files:
                markup = types.InlineKeyboardMarkup(row_width=1)
                for ef in existing_files:
                    markup.add(
                        types.InlineKeyboardButton(
                            f"🔄 বিদ্যমান বট রিপ্লেস করুন: {ef}",
                            callback_data=f"replace_prompt|{ef}",
                        )
                    )
                bot.send_message(
                    message.chat.id,
                    "⚠️ আপনার খালি বট স্লট নেই! তবে বট ডিলিট না করেই নিচের বিদ্যমান বট ফাইলটি নতুন `.py` দিয়ে রিপ্লেস করতে পারেন, অথবা নতুন বট চালাতে **'💎 প্ল্যান কিনুন'** থেকে নতুন প্ল্যান কিনুন:",
                    parse_mode="Markdown",
                    reply_markup=markup,
                )
            else:
                bot.send_message(
                    message.chat.id,
                    "⚠️ আপনার বর্তমান প্ল্যানের বট স্লট পূর্ণ হয়ে গেছে! প্রতিটি প্ল্যানে ১টি করে বট চালানো যায়। নতুন বট চালাতে **'💎 প্ল্যান কিনুন'** থেকে নতুন প্ল্যান কিনুন।",
                    parse_mode="Markdown",
                )
            return

    msg = bot.send_message(
        message.chat.id,
        f"📎 অনুগ্রহ করে আপনার পাইথন বট ফাইলটি পাঠান (ফাইলের শেষে `.py` থাকতে হবে, সর্বোচ্চ সাইজ **{MAX_FILE_SIZE_MB:g} MB**, যেমন: `my_bot.py`):",
        parse_mode="Markdown",
    )
    bot.register_next_step_handler(msg, handle_uploaded_file)


def handle_uploaded_file(message, replace_target_file=None):
    if check_banned(message):
        return
    if not message.document:
        bot.send_message(
            message.chat.id,
            "❌ দয়া করে একটি ডকুমেন্ট ফাইল (`.py`) পাঠান।",
            parse_mode="Markdown",
        )
        return

    file_size = int(getattr(message.document, "file_size", 0) or 0)
    if file_size > MAX_FILE_SIZE_BYTES:
        bot.send_message(
            message.chat.id,
            f"❌ ফাইলটির সাইজ অনুমোদিত সীমা (**{MAX_FILE_SIZE_MB:g} MB**) ছাড়িয়ে গেছে! ছোট বা পরিচ্ছন্ন `.py` ফাইল পাঠান।",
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
    now = time.time()

    if replace_target_file:
        old_target = os.path.basename(replace_target_file)
        old_key = f"{user_id}_{old_target}"
        old_proc = running_processes.pop(old_key, None)
        if old_proc and old_proc.poll() is None:
            old_proc.terminate()
            try:
                old_proc.wait(timeout=2)
            except Exception:
                old_proc.kill()
        ram_warned_bots.discard(old_key)
        old_path = os.path.join(UPLOAD_DIR, user_id, old_target)
        if old_target != file_name and os.path.exists(old_path):
            try:
                os.remove(old_path)
            except Exception:
                pass
        with db_lock:
            conn = get_conn()
            cur = conn.cursor()
            cur.execute(
                """
                UPDATE user_plan_slots
                SET assigned_file = ?
                WHERE user_id = ? AND assigned_file = ?
                """,
                (file_name, user_id, old_target),
            )
            conn.commit()
            conn.close()
    elif not is_admin(message):
        with db_lock:
            conn = get_conn()
            cur = conn.cursor()
            cur.execute(
                """
                SELECT * FROM user_plan_slots
                WHERE user_id = ? AND expiry > ? AND (assigned_file IS NULL OR assigned_file = '')
                ORDER BY slot_id ASC LIMIT 1
                """,
                (user_id, now),
            )
            free_slot = cur.fetchone()
            if free_slot is None:
                conn.close()
                bot.send_message(
                    message.chat.id,
                    "⚠️ আপনার খালি বট স্লট নেই! নতুন বট চালাতে নতুন প্ল্যান কিনুন।",
                )
                return
            cur.execute(
                "UPDATE user_plan_slots SET assigned_file = ? WHERE slot_id = ?",
                (file_name, free_slot["slot_id"]),
            )
            conn.commit()
            conn.close()

    file_info = bot.get_file(message.document.file_id)
    downloaded_file = bot.download_file(file_info.file_path)
    if len(downloaded_file) > MAX_FILE_SIZE_BYTES:
        bot.send_message(
            message.chat.id,
            f"❌ ফাইলটির সাইজ অনুমোদিত সীমা (**{MAX_FILE_SIZE_MB:g} MB**) ছাড়িয়ে গেছে!",
            parse_mode="Markdown",
        )
        return

    user_folder = os.path.join(UPLOAD_DIR, user_id)
    os.makedirs(user_folder, exist_ok=True)
    file_path = os.path.join(user_folder, file_name)

    with open(file_path, "wb") as f:
        f.write(downloaded_file)

    restart_history.pop(f"{user_id}_{file_name}", None)
    ram_warned_bots.discard(f"{user_id}_{file_name}")

    user = ensure_user(message)
    files_list = list(user.get("files", []))
    if replace_target_file:
        old_target = os.path.basename(replace_target_file)
        files_list = [file_name if x == old_target else x for x in files_list]
        if file_name not in files_list:
            files_list.append(file_name)
        update_user_files(user_id, files_list)
        bot.send_message(
            message.chat.id,
            f"🔄 `{old_target}` রিপ্লেস হয়ে নতুন `{file_name}` আপলোড হয়েছে! বট চালু করা হচ্ছে...",
            parse_mode="Markdown",
        )
    else:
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
    ram_warned_bots.discard(process_key)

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
            types.InlineKeyboardButton("📤 রিপ্লেস", callback_data=f"replace_prompt|{f}"),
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
    func=lambda call: call.data.startswith(("restart|", "stop|", "replace_prompt|", "log|", "del|"))
)
def file_control(call):
    action, file_name = call.data.split("|", 1)
    user_id = str(call.from_user.id)
    process_key = f"{user_id}_{file_name}"
    file_path = os.path.join(UPLOAD_DIR, user_id, file_name)

    if action == "replace_prompt":
        bot.answer_callback_query(call.id)
        msg = bot.send_message(
            call.message.chat.id,
            f"📤 `{file_name}` ফাইলটি রিপ্লেস করতে নতুন `.py` বট ফাইলটি পাঠান:",
            parse_mode="Markdown",
        )
        bot.register_next_step_handler(msg, handle_uploaded_file, file_name)
        return

    if action == "restart":
        if not is_admin_id(call.from_user.id, call.from_user.username or ""):
            now = time.time()
            with db_lock:
                conn = get_conn()
                cur = conn.cursor()
                cur.execute(
                    "SELECT 1 FROM user_plan_slots WHERE user_id = ? AND assigned_file = ? AND expiry > ?",
                    (user_id, file_name, now),
                )
                has_valid_slot = cur.fetchone() is not None
                conn.close()

            if not has_valid_slot:
                proc = running_processes.pop(process_key, None)
                if proc and proc.poll() is None:
                    proc.terminate()
                bot.answer_callback_query(
                    call.id, "এই বটের প্ল্যানের মেয়াদ শেষ!", show_alert=True
                )
                bot.send_message(
                    call.message.chat.id,
                    f"❌ `{file_name}` বটটির প্ল্যানের মেয়াদ শেষ হয়ে গেছে। চালু করতে নতুন প্ল্যান নিন।",
                    parse_mode="Markdown",
                )
                return
        restart_history.pop(process_key, None)
        bot.answer_callback_query(call.id, "রিস্টার্ট হচ্ছে...")
        start_bot_process(call.message.chat.id, user_id, file_name, file_path)

    elif action == "stop":
        proc = running_processes.get(process_key)
        if proc and proc.poll() is None:
            proc.terminate()
        running_processes.pop(process_key, None)
        ram_warned_bots.discard(process_key)
        with db_lock:
            conn = get_conn()
            cur = conn.cursor()
            cur.execute(
                "UPDATE user_plan_slots SET assigned_file = '' WHERE user_id = ? AND assigned_file = ?",
                (user_id, file_name),
            )
            conn.commit()
            conn.close()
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
        restart_history.pop(process_key, None)
        ram_warned_bots.discard(process_key)

        if os.path.exists(file_path):
            os.remove(file_path)

        with db_lock:
            conn = get_conn()
            cur = conn.cursor()
            cur.execute(
                "UPDATE user_plan_slots SET assigned_file = '' WHERE user_id = ? AND assigned_file = ?",
                (user_id, file_name),
            )
            conn.commit()
            conn.close()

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
    ensure_user(message)
    plans = get_all_plans()
    if not plans:
        bot.send_message(
            message.chat.id, "⚠️ বর্তমানে কোনো প্ল্যান সেট করা নেই।"
        )
        return

    # প্রতিটি প্ল্যানকে আলাদা আলাদা ফরমেটে পাঠানো হচ্ছে: ফ্রি, ১ মাস, ২ মাস, ৩ মাস
    if "free_1h" in plans:
        p = plans["free_1h"]
        markup = types.InlineKeyboardMarkup()
        markup.add(
            types.InlineKeyboardButton(
                f"🆓 ফ্রি প্ল্যান নিন ({p['duration_label']})",
                callback_data="buy|free_1h",
            )
        )
        bot.send_message(
            message.chat.id,
            f"🆓 **ফ্রি ট্রায়াল ফরমেট (শুধুমাত্র একবার)**\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"• প্ল্যান: **{p['name']}**\n"
            f"• বট লিমিট: **১টি বট**\n"
            f"• মেয়াদ: **{p['duration_label']}**",
            parse_mode="Markdown",
            reply_markup=markup,
        )

    monthly_order = [
        ("month_1", "📅 **১ মাস প্ল্যান ফরমেট**"),
        ("month_2", "📅 **২ মাস প্ল্যান ফরমেট**"),
        ("month_3", "📅 **৩ মাস প্ল্যান ফরমেট**"),
    ]
    for key, header_txt in monthly_order:
        if key in plans:
            p = plans[key]
            price_txt = _format_price_bdt(p["price"])
            markup = types.InlineKeyboardMarkup()
            markup.add(
                types.InlineKeyboardButton(
                    f"🛒 {p['name']} কিনুন ({price_txt})",
                    callback_data=f"buy|{key}",
                )
            )
            bot.send_message(
                message.chat.id,
                f"{header_txt}\n"
                f"━━━━━━━━━━━━━━━━━━\n"
                f"• প্যাকেজ: **{p['name']}**\n"
                f"• মূল্য: **{price_txt}**\n"
                f"• বট লিমিট: **১টি বট**\n"
                f"• মেয়াদ: **{p['duration_label']}**",
                parse_mode="Markdown",
                reply_markup=markup,
            )

    extra_keys = [
        k for k in plans.keys() if k not in {"free_1h", "month_1", "month_2", "month_3"}
    ]
    for key in extra_keys:
        p = plans[key]
        price_txt = _format_price_bdt(p["price"])
        markup = types.InlineKeyboardMarkup()
        markup.add(
            types.InlineKeyboardButton(
                f"🛒 {p['name']} ({price_txt})", callback_data=f"buy|{key}"
            )
        )
        bot.send_message(
            message.chat.id,
            f"📦 **{p['name']} ফরমেট**\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"• মূল্য: **{price_txt}**\n"
            f"• বট লিমিট: **{p['limit']}টি বট**\n"
            f"• মেয়াদ: **{p['duration_label']}**",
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

    uid = str(call.from_user.id)
    user_rec = get_user_record(uid)

    if float(plan["price"]) <= 0 or plan_key == "free_1h":
        if (
            not is_admin_id(call.from_user.id, call.from_user.username or "")
            and user_rec
            and user_rec.get("free_trial_used")
        ):
            bot.answer_callback_query(
                call.id, "ফ্রি প্ল্যান শুধু একবারই নেওয়া যায়!", show_alert=True
            )
            bot.send_message(
                call.message.chat.id,
                "❌ আপনি ইতিমধ্যে একবার **ফ্রি প্ল্যান** ব্যবহার করেছেন। ফ্রি প্ল্যান শুধু একবারই নেওয়া যাবে।",
                parse_mode="Markdown",
            )
            return

        apply_plan_to_user(
            uid,
            plan["name"],
            1,
            plan["ram_mb"],
            plan["days"],
            duration_seconds=plan["duration_seconds"],
            is_free_trial=True,
            is_paid_purchase=False,
            plan_key=plan_key,
        )
        bot.answer_callback_query(call.id, "ফ্রি প্ল্যান চালু হয়েছে!")
        bot.send_message(
            call.message.chat.id,
            f"🎁 **{plan['name']}** অ্যাক্টিভ করা হয়েছে!\n"
            f"⏳ মেয়াদ: **{plan['duration_label']}** | 🤖 বট লিমিট: **১টি বট**\n"
            f"ℹ️ নোট: ফ্রি প্ল্যান শুধু একবারই নেওয়া যাবে।",
            parse_mode="Markdown",
        )
        return

    wallet_bal = float(user_rec.get("wallet_balance", 0.0)) if user_rec else 0.0

    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(
        types.InlineKeyboardButton("📲 বিকাশ", callback_data=f"paymethod|{plan_key}|bkash"),
        types.InlineKeyboardButton("📲 নগদ", callback_data=f"paymethod|{plan_key}|nagad"),
        types.InlineKeyboardButton("📲 রকেট", callback_data=f"paymethod|{plan_key}|rocket"),
        types.InlineKeyboardButton(
            f"💰 ওয়ালেট ({_format_bdt(wallet_bal)})",
            callback_data=f"paymethod|{plan_key}|wallet",
        ),
    )

    bot.send_message(
        call.message.chat.id,
        "পেমেন্ট মাধ্যম নির্বাচন করুন:",
        reply_markup=markup,
    )


@bot.callback_query_handler(func=lambda call: call.data.startswith("paymethod|"))
def select_payment_method(call):
    _, plan_key, method_key = call.data.split("|", 2)
    plans = get_all_plans()
    plan = plans.get(plan_key)
    if not plan:
        bot.answer_callback_query(call.id, "প্ল্যানটি পাওয়া যায়নি।")
        return

    method_label = PAYMENT_METHODS.get(method_key, method_key)
    uid = str(call.from_user.id)
    price_val = float(plan["price"])

    if method_key == "wallet":
        with db_lock:
            conn = get_conn()
            cur = conn.cursor()
            cur.execute("SELECT wallet_balance FROM users WHERE user_id = ?", (uid,))
            urow = cur.fetchone()
            bal = float(urow["wallet_balance"] or 0.0) if urow else 0.0
            if bal < price_val:
                conn.close()
                bot.answer_callback_query(
                    call.id, "ওয়ালেটে পর্যাপ্ত ব্যালেন্স নেই!", show_alert=True
                )
                bot.send_message(
                    call.message.chat.id,
                    f"❌ আপনার ওয়ালেটে পর্যাপ্ত ব্যালেন্স নেই!\n"
                    f"প্রয়োজন: **{_format_bdt(price_val)}** | আপনার ব্যালেন্স: **{_format_bdt(bal)}**",
                    parse_mode="Markdown",
                )
                return

            cur.execute(
                """
                UPDATE users
                SET wallet_balance = wallet_balance - ?
                WHERE user_id = ?
                """,
                (price_val, uid),
            )
            conn.commit()
            conn.close()

        apply_plan_to_user(
            uid,
            plan["name"],
            1,
            plan["ram_mb"],
            plan["days"],
            duration_seconds=plan["duration_seconds"],
            is_free_trial=False,
            is_paid_purchase=True,
            plan_key=plan_key,
        )
        bot.answer_callback_query(call.id, "ওয়ালেট থেকে প্ল্যান চালু হয়েছে!")
        bot.send_message(
            call.message.chat.id,
            f"✅ ওয়ালেট থেকে **{_format_bdt(price_val)}** কেটে নেওয়া হয়েছে এবং **{plan['name']}** ({plan['duration_label']}) চালু করা হয়েছে! এই প্ল্যানে **১টি নতুন বট** চালাতে পারবেন।",
            parse_mode="Markdown",
        )
        return

    pay_nums = get_payment_numbers()
    selected_num = pay_nums.get(method_key, "01XXXXXXXXX")
    price_txt = _format_price_bdt(price_val)
    text = (
        f"💳 **পেমেন্ট মাধ্যম: {method_label}**\n"
        f"📞 নম্বর (Send Money / Personal): `{selected_num}`\n"
        f"📦 প্ল্যান: **{plan['name']}** ({plan['duration_label']})\n"
        f"💰 মূল্য: **{price_txt}** | 🤖 লিমিট: **১টি বট**\n\n"
        "পেমেন্ট করার পর **Transaction ID** অথবা **যে বিকাশ/নগদ/রকেট নম্বর থেকে টাকা পাঠিয়েছেন তার শেষ ৩-৪টি ডিজিট** পাঠান (যেমন: `4829` অথবা `TXN987654`)।\n"
        "📸 চাইলে **টাকা পাঠানোর স্ক্রিনশট** (ক্যাপশনে নম্বর/TxID সহ বা স্ক্রিনশট একাই) পাঠাতে পারেন।"
    )
    msg = bot.send_message(call.message.chat.id, text, parse_mode="Markdown")
    bot.register_next_step_handler(msg, submit_txid, plan_key, method_key)


def submit_txid(message, plan_key, payment_method="bkash"):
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

        cur.execute(
            "SELECT 1 FROM pending_payments WHERE user_id = ? AND txid = ? AND plan_key = ?",
            (user_id, proof_value, plan_key),
        )
        if cur.fetchone():
            conn.close()
            bot.send_message(
                message.chat.id,
                "⚠️ এই পেমেন্ট রিকোয়েস্টটি ইতিমধ্যে পেন্ডিং অবস্থায় আছে। অ্যাডমিন অনুমোদনের জন্য অপেক্ষা করুন।",
            )
            return

        req_id = f"{user_id}_{int(time.time())}"
        cur.execute(
            """
            INSERT INTO pending_payments
                (req_id, user_id, username, plan_key, txid, proof_type, photo_file_id, payment_method, req_type, deposit_amount)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'plan', 0.0)
            """,
            (
                req_id,
                user_id,
                uname,
                plan_key,
                proof_value,
                proof_type,
                photo_file_id,
                payment_method,
            ),
        )
        conn.commit()
        conn.close()

    method_label = PAYMENT_METHODS.get(payment_method, payment_method)
    bot.send_message(
        message.chat.id,
        f"✅ আপনার পেমেন্ট রিকোয়েস্ট (**{method_label} | {proof_type}:** `{proof_value}`) অ্যাডমিনের কাছে পাঠানো হয়েছে। অনুমোদন পেলে প্ল্যান চালু হবে।",
        parse_mode="Markdown",
    )

    plans = get_all_plans()
    plan = plans.get(plan_key, {})
    admin_msg = (
        f"🔔 **নতুন পেমেন্ট রিকোয়েস্ট**\n"
        f"👤 ইউজার: `{user_id}` (@{message.from_user.username or 'N/A'})\n"
        f"📦 প্ল্যান: **{plan.get('name', plan_key)}**\n"
        f"💳 মাধ্যম: **{method_label}**\n"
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
    referrer_to_reward = ""
    paid_bonus_amount = 0.0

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

        req_cols = set(req.keys())
        uid = req["user_id"]
        plan_key = req["plan_key"]
        txid = req["txid"]
        proof_type = req["proof_type"] or "Payment Proof"
        req_type = req["req_type"] if "req_type" in req_cols and req["req_type"] else "plan"
        deposit_amount = float(req["deposit_amount"] or 0.0) if "req_type" in req_cols else 0.0

        # ওয়ালেট ডিপোজিট অনুমোদন বা বাতিল
        if req_type == "deposit" or plan_key == "wallet_deposit":
            if action == "approve_pay" and deposit_amount >= MIN_DEPOSIT_AMOUNT:
                if proof_type == "Transaction ID":
                    cur.execute(
                        "INSERT OR IGNORE INTO used_txids (txid) VALUES (?)",
                        (txid,),
                    )
                cur.execute("SELECT user_id FROM users WHERE user_id = ?", (uid,))
                if cur.fetchone() is None:
                    cur.execute(
                        """
                        INSERT INTO users (user_id, username, plan, file_limit, ram_mb, expiry, banned, warned_24h, expired_notified, files_json, wallet_balance)
                        VALUES (?, '', 'Free', 0, 128, 0, 0, 0, 0, '[]', ?)
                        """,
                        (uid, deposit_amount),
                    )
                else:
                    cur.execute(
                        """
                        UPDATE users
                        SET wallet_balance = COALESCE(wallet_balance, 0) + ?
                        WHERE user_id = ?
                        """,
                        (deposit_amount, uid),
                    )
                cur.execute("DELETE FROM pending_payments WHERE req_id = ?", (req_id,))
                conn.commit()
                conn.close()

                amt_txt = _format_bdt(deposit_amount)
                status_line = f"✅ Deposit Approved ({amt_txt} | {proof_type}): `{txid}` for `{uid}`"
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
                        f"🎉 আপনার ওয়ালেটে **{amt_txt}** সফলভাবে যোগ করা হয়েছে!",
                        parse_mode="Markdown",
                    )
                except Exception:
                    pass
                return
            else:
                cur.execute("DELETE FROM pending_payments WHERE req_id = ?", (req_id,))
                conn.commit()
                conn.close()
                status_line = f"❌ Deposit Rejected ({proof_type}): `{txid}` for `{uid}`"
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
                        f"❌ আপনার ওয়ালেট ডিপোজিট রিকোয়েস্ট (`{txid}`) বাতিল করা হয়েছে।",
                    )
                except Exception:
                    pass
                return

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
            new_slot_expiry = now + dur_sec
            added_limit = 1 if plan_key in {"free_1h", "month_1", "month_2", "month_3"} else int(plan_row["file_limit"] or 1)
            added_ram = int(plan_row["ram_mb"] or 256)

            cur.execute("SELECT * FROM users WHERE user_id = ?", (uid,))
            urow = cur.fetchone()
            current_expiry = float(urow["expiry"] or 0) if urow else 0.0
            max_expiry = max(current_expiry, new_slot_expiry)
            new_warned = 0 if (max_expiry - now) > WARN_BEFORE_SECONDS else 1
            is_free_flag = 1 if (float(plan_row["price"] or 0) <= 0 or plan_key == "free_1h") else 0

            if urow is None:
                cur.execute(
                    """
                    INSERT INTO users (user_id, username, plan, file_limit, ram_mb, expiry, banned, warned_24h, expired_notified, files_json, free_trial_used)
                    VALUES (?, '', ?, ?, ?, ?, 0, ?, 0, '[]', ?)
                    """,
                    (
                        uid,
                        plan_row["name"],
                        added_limit,
                        added_ram,
                        max_expiry,
                        new_warned,
                        is_free_flag,
                    ),
                )
            else:
                cur.execute(
                    "SELECT COALESCE(SUM(file_limit), 0) AS total_lim FROM user_plan_slots WHERE user_id = ? AND expiry > ?",
                    (uid, now),
                )
                prev_slots_lim = int(cur.fetchone()["total_lim"] or 0)
                new_limit = prev_slots_lim + added_limit
                new_ram = max(int(urow["ram_mb"] or 128), added_ram)
                cur.execute(
                    """
                    UPDATE users
                    SET plan = ?, file_limit = ?, ram_mb = ?, expiry = ?, warned_24h = ?, expired_notified = 0,
                        free_trial_used = CASE WHEN ? = 1 THEN 1 ELSE COALESCE(free_trial_used, 0) END
                    WHERE user_id = ?
                    """,
                    (
                        plan_row["name"],
                        new_limit,
                        new_ram,
                        max_expiry,
                        new_warned,
                        is_free_flag,
                        uid,
                    ),
                )

            cur.execute(
                """
                INSERT INTO user_plan_slots
                    (user_id, plan_key, plan_name, file_limit, ram_mb, expiry, is_free, assigned_file)
                VALUES (?, ?, ?, ?, ?, ?, ?, '')
                """,
                (
                    uid,
                    plan_key,
                    plan_row["name"],
                    added_limit,
                    added_ram,
                    new_slot_expiry,
                    is_free_flag,
                ),
            )

            if float(plan_row["price"] or 0) > 0:
                cur.execute("SELECT * FROM users WHERE user_id = ?", (uid,))
                u_after = cur.fetchone()
                ref_by = (u_after["referred_by"] or "").strip() if u_after and "referred_by" in u_after.keys() else ""
                already_paid_ref = bool(u_after["paid_ref_bonus_given"]) if u_after and "paid_ref_bonus_given" in u_after.keys() else False
                if ref_by and not already_paid_ref and ref_by != uid:
                    cur.execute(
                        """
                        UPDATE users
                        SET wallet_balance = COALESCE(wallet_balance, 0) + ?
                        WHERE user_id = ?
                        """,
                        (REFERRAL_PAID_BONUS, ref_by),
                    )
                    cur.execute(
                        "UPDATE users SET paid_ref_bonus_given = 1 WHERE user_id = ?",
                        (uid,),
                    )
                    referrer_to_reward = ref_by
                    paid_bonus_amount = REFERRAL_PAID_BONUS

            cur.execute("DELETE FROM pending_payments WHERE req_id = ?", (req_id,))
            conn.commit()
            conn.close()

            if referrer_to_reward and paid_bonus_amount > 0:
                try:
                    bot.send_message(
                        int(referrer_to_reward),
                        f"🎉 আপনার রেফার করা ইউজার (`{uid}`) পেইড প্ল্যান কিনেছেন! রেফারেল বোনাস হিসেবে আপনার ওয়ালেটে **{_format_bdt(paid_bonus_amount)}** যোগ হয়েছে।",
                        parse_mode="Markdown",
                    )
                except Exception:
                    pass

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
                    f"🎉 আপনার **{plan_row['name']}** প্ল্যান অ্যাক্টিভ করা হয়েছে! (নতুন ১টি বট চালানোর স্লট যুক্ত হয়েছে)",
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
            "💵 ওয়ালেট ব্যালেন্স অ্যাডজাস্ট",
            callback_data="admin_adjust_wallet",
        ),
        types.InlineKeyboardButton(
            "🔎 ইউজার তথ্য দেখুন",
            callback_data="admin_user_info",
        ),
        types.InlineKeyboardButton(
            "✏️ প্ল্যান এডিট করুন",
            callback_data="admin_edit_plan",
        ),
        types.InlineKeyboardButton(
            "📣 ব্রডকাস্ট মেসেজ",
            callback_data="admin_broadcast",
        ),
        types.InlineKeyboardButton(
            "💳 পেমেন্ট নম্বর সেট করুন",
            callback_data="admin_payment_numbers",
        ),
        types.InlineKeyboardButton(
            "▶️ সব অ্যাক্টিভ বট চালু করুন",
            callback_data="admin_start_all",
        ),
        types.InlineKeyboardButton(
            "⛔ নির্দিষ্ট ইউজারের বট বন্ধ করুন",
            callback_data="admin_stop_user_bots",
        ),
        types.InlineKeyboardButton(
            "🧹 পুরনো লগ পরিষ্কার করুন",
            callback_data="admin_clear_logs",
        ),
        types.InlineKeyboardButton(
            "💾 ব্যাকআপ নিন",
            callback_data="admin_backup_now",
        ),
        types.InlineKeyboardButton(
            "🛑 সব ইউজার বট বন্ধ করুন",
            callback_data="admin_stop_all",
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


@bot.callback_query_handler(func=lambda call: call.data == "admin_stop_user_bots")
def admin_stop_user_bots_prompt(call):
    if not is_admin(call):
        bot.answer_callback_query(
            call.id, "শুধুমাত্র অ্যাডমিন এই বাটন ব্যবহার করতে পারবেন।", show_alert=True
        )
        return
    bot.answer_callback_query(call.id)
    msg = bot.send_message(
        call.message.chat.id,
        "⛔ যে ইউজারের সব চলমান বট বন্ধ করতে চান তার **User ID** লিখুন:",
        parse_mode="Markdown",
    )
    bot.register_next_step_handler(msg, admin_stop_user_bots_step)


def admin_stop_user_bots_step(message):
    if not is_admin(message):
        return
    uid = (message.text or "").strip()
    if not uid.isdigit():
        bot.send_message(message.chat.id, "❌ সঠিক সংখ্যায় User ID লিখুন।")
        return
    stopped_files = stop_user_bots(uid)
    if stopped_files:
        joined = ", ".join(f"`{f}`" for f in stopped_files)
        bot.send_message(
            message.chat.id,
            f"⛔ ইউজার `{uid}`-এর বটগুলো বন্ধ করা হয়েছে: {joined}",
            parse_mode="Markdown",
        )
    else:
        bot.send_message(
            message.chat.id,
            f"ℹ️ ইউজার `{uid}`-এর কোনো চলমান বট পাওয়া যায়নি।",
            parse_mode="Markdown",
        )


@bot.callback_query_handler(func=lambda call: call.data == "admin_clear_logs")
def admin_clear_logs_callback(call):
    if not is_admin(call):
        bot.answer_callback_query(
            call.id, "শুধুমাত্র অ্যাডমিন এই বাটন ব্যবহার করতে পারবেন।", show_alert=True
        )
        return
    removed = clear_old_logs()
    bot.answer_callback_query(call.id, f"{removed}টি লগ ফাইল মুছে ফেলা হয়েছে।")
    bot.send_message(
        call.message.chat.id,
        f"🧹 মোট **{removed}**টি পুরনো লগ ফাইল পরিষ্কার করা হয়েছে।",
        parse_mode="Markdown",
    )


@bot.callback_query_handler(func=lambda call: call.data == "admin_backup_now")
def admin_backup_now_callback(call):
    if not is_admin(call):
        bot.answer_callback_query(
            call.id, "শুধুমাত্র অ্যাডমিন এই বাটন ব্যবহার করতে পারবেন।", show_alert=True
        )
        return
    bot.answer_callback_query(call.id, "ব্যাকআপ তৈরি হচ্ছে...")
    try:
        archive_name = create_system_backup()
        bot.send_message(
            call.message.chat.id,
            f"💾 ব্যাকআপ সফলভাবে তৈরি হয়েছে!\nফাইল: `{archive_name}`",
            parse_mode="Markdown",
        )
    except Exception as e:
        bot.send_message(
            call.message.chat.id,
            f"❌ ব্যাকআপ তৈরি করতে সমস্যা হয়েছে: `{e}`",
            parse_mode="Markdown",
        )


@bot.callback_query_handler(func=lambda call: call.data == "admin_start_all")
def admin_start_all_bots(call):
    if not is_admin(call):
        bot.answer_callback_query(
            call.id, "শুধুমাত্র অ্যাডমিন এই বাটন ব্যবহার করতে পারবেন।", show_alert=True
        )
        return
    started_cnt = auto_recover_active_bots(force_start_all=True)
    bot.answer_callback_query(call.id, f"{started_cnt}টি বট চালু করা হয়েছে।")
    bot.send_message(
        call.message.chat.id,
        f"▶️ অ্যাডমিন অ্যাকশন: অ্যাক্টিভ স্লট থাকা **{started_cnt}**টি বট চালু করা হয়েছে।",
        parse_mode="Markdown",
    )


@bot.callback_query_handler(func=lambda call: call.data == "admin_edit_plan")
def admin_edit_plan_menu(call):
    if not is_admin(call):
        bot.answer_callback_query(
            call.id, "শুধুমাত্র অ্যাডমিন এই বাটন ব্যবহার করতে পারবেন।", show_alert=True
        )
        return
    plans = get_all_plans()
    if not plans:
        bot.answer_callback_query(call.id, "কোনো প্ল্যান পাওয়া যায়নি।")
        return

    bot.answer_callback_query(call.id)
    markup = types.InlineKeyboardMarkup(row_width=1)
    lines = ["✏️ **প্ল্যান এডিট করুন**", "━━━━━━━━━━━━━━━━━━"]
    for pkey, pinfo in plans.items():
        lines.append(
            f"• `{pkey}` — **{pinfo['name']}** | {_format_price_bdt(pinfo['price'])} | {pinfo['days']} দিন"
        )
        markup.add(
            types.InlineKeyboardButton(
                f"✏️ {pinfo['name']} ({_format_price_bdt(pinfo['price'])}, {pinfo['days']}d)",
                callback_data=f"edit_plan_key|{pkey}",
            )
        )
    bot.send_message(
        call.message.chat.id,
        "\n".join(lines) + "\n\nযে প্ল্যানের দাম বা দিন বদলাতে চান তা নির্বাচন করুন:",
        parse_mode="Markdown",
        reply_markup=markup,
    )


@bot.callback_query_handler(func=lambda call: call.data.startswith("edit_plan_key|"))
def admin_edit_plan_prompt(call):
    if not is_admin(call):
        bot.answer_callback_query(
            call.id, "শুধুমাত্র অ্যাডমিন এই বাটন ব্যবহার করতে পারবেন।", show_alert=True
        )
        return
    pkey = call.data.split("|", 1)[1]
    plans = get_all_plans()
    pinfo = plans.get(pkey)
    if not pinfo:
        bot.answer_callback_query(call.id, "প্ল্যানটি পাওয়া যায়নি।")
        return

    bot.answer_callback_query(call.id)
    msg = bot.send_message(
        call.message.chat.id,
        f"✏️ **{pinfo['name']}** (`{pkey}`) এডিট করুন\n"
        f"বর্তমান মূল্য: **{_format_price_bdt(pinfo['price'])}** | বর্তমান দিন: **{pinfo['days']}**\n\n"
        f"নতুন মূল্য ও দিন লিখুন: `নতুন_দাম | নতুন_দিন`\n"
        f"উদাহরণ: `300 | 30`",
        parse_mode="Markdown",
    )
    bot.register_next_step_handler(msg, admin_edit_plan_save, pkey)


def admin_edit_plan_save(message, pkey):
    if not is_admin(message):
        return
    raw = (message.text or "").strip()
    parts = [p.strip() for p in raw.split("|")]
    if len(parts) != 2:
        bot.send_message(
            message.chat.id,
            "❌ সঠিক ফরম্যাট লিখুন: `নতুন_দাম | নতুন_দিন` (যেমন: `300 | 30`)",
            parse_mode="Markdown",
        )
        return
    try:
        new_price = float(parts[0])
        new_days = int(parts[1])
        if new_price < 0 or new_days <= 0:
            raise ValueError()
    except ValueError:
        bot.send_message(
            message.chat.id,
            "❌ মূল্য (০ বা তার বেশি) ও দিন (১ বা তার বেশি) সঠিক সংখ্যায় লিখুন।",
        )
        return

    new_dur_sec = float(new_days) * 86400.0
    new_dur_label = _format_duration_label(new_dur_sec, new_days)

    with db_lock:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute(
            """
            UPDATE plans
            SET price = ?, days = ?, duration_seconds = ?, duration_label = ?
            WHERE plan_key = ?
            """,
            (new_price, new_days, new_dur_sec, new_dur_label, pkey),
        )
        updated = cur.rowcount
        conn.commit()
        conn.close()

    if updated:
        bot.send_message(
            message.chat.id,
            f"✅ `{pkey}` প্ল্যান আপডেট হয়েছে!\n"
            f"• নতুন মূল্য: **{_format_price_bdt(new_price)}**\n"
            f"• নতুন মেয়াদ: **{new_dur_label}** ({new_days} দিন)",
            parse_mode="Markdown",
        )
    else:
        bot.send_message(message.chat.id, f"⚠️ `{pkey}` প্ল্যানটি পাওয়া যায়নি।")


@bot.callback_query_handler(func=lambda call: call.data == "admin_adjust_wallet")
def admin_adjust_wallet_prompt(call):
    if not is_admin(call):
        bot.answer_callback_query(
            call.id, "শুধুমাত্র অ্যাডমিন এই বাটন ব্যবহার করতে পারবেন।", show_alert=True
        )
        return
    bot.answer_callback_query(call.id)
    msg = bot.send_message(
        call.message.chat.id,
        "💵 **ওয়ালেট ব্যালেন্স অ্যাডজাস্ট করুন**\n"
        "লিখুন: `ইউজার_আইডি | +টাকা` অথবা `ইউজার_আইডি | -টাকা`\n"
        "উদাহরণ:\n"
        "• `123456789 | +50` (৫০ টাকা যোগ হবে)\n"
        "• `123456789 | -20` (২০ টাকা কাটা হবে)",
        parse_mode="Markdown",
    )
    bot.register_next_step_handler(msg, admin_adjust_wallet_step)


def admin_adjust_wallet_step(message):
    if not is_admin(message):
        return
    raw = (message.text or "").strip()
    parts = [p.strip() for p in raw.split("|")]
    if len(parts) != 2 or not parts[0].isdigit():
        bot.send_message(
            message.chat.id,
            "❌ সঠিক ফরম্যাট লিখুন। যেমন: `123456789 | +50` বা `123456789 | -20`",
            parse_mode="Markdown",
        )
        return

    uid = parts[0]
    try:
        delta = float(parts[1])
    except ValueError:
        bot.send_message(message.chat.id, "❌ সঠিক টাকার পরিমাণ লিখুন।")
        return

    with db_lock:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT wallet_balance FROM users WHERE user_id = ?", (uid,))
        row = cur.fetchone()
        if row is None:
            cur.execute(
                """
                INSERT INTO users (user_id, username, plan, file_limit, ram_mb, expiry, banned, warned_24h, expired_notified, files_json, wallet_balance)
                VALUES (?, '', 'Free', 0, 128, 0, 0, 0, 0, '[]', 0.0)
                """,
                (uid,),
            )
            cur_bal = 0.0
        else:
            cur_bal = float(row["wallet_balance"] or 0.0)

        new_bal = max(0.0, cur_bal + delta)
        actual_change = new_bal - cur_bal
        cur.execute(
            "UPDATE users SET wallet_balance = ? WHERE user_id = ?",
            (new_bal, uid),
        )
        conn.commit()
        conn.close()

    bot.send_message(
        message.chat.id,
        f"✅ ইউজার `{uid}`-এর ওয়ালেট আপডেট হয়েছে!\n"
        f"• পরিবর্তন: **{_format_bdt(actual_change)}**\n"
        f"• নতুন ব্যালেন্স: **{_format_bdt(new_bal)}**",
        parse_mode="Markdown",
    )
    try:
        if actual_change >= 0:
            bot.send_message(
                int(uid),
                f"💰 অ্যাডমিন আপনার ওয়ালেটে **{_format_bdt(actual_change)}** যোগ করেছেন। বর্তমান ব্যালেন্স: **{_format_bdt(new_bal)}**।",
                parse_mode="Markdown",
            )
        else:
            bot.send_message(
                int(uid),
                f"💰 অ্যাডমিন আপনার ওয়ালেট থেকে **{_format_bdt(abs(actual_change))}** সমন্বয় করেছেন। বর্তমান ব্যালেন্স: **{_format_bdt(new_bal)}**।",
                parse_mode="Markdown",
            )
    except Exception:
        pass


@bot.callback_query_handler(func=lambda call: call.data == "admin_user_info")
def admin_user_info_prompt(call):
    if not is_admin(call):
        bot.answer_callback_query(
            call.id, "শুধুমাত্র অ্যাডমিন এই বাটন ব্যবহার করতে পারবেন।", show_alert=True
        )
        return
    bot.answer_callback_query(call.id)
    msg = bot.send_message(
        call.message.chat.id,
        "🔎 যে ইউজারের তথ্য দেখতে চান তার **User ID** লিখুন:",
        parse_mode="Markdown",
    )
    bot.register_next_step_handler(msg, admin_user_info_step)


def admin_user_info_step(message):
    if not is_admin(message):
        return
    uid = (message.text or "").strip()
    if not uid.isdigit():
        bot.send_message(message.chat.id, "❌ সঠিক সংখ্যায় User ID লিখুন।")
        return

    rec = get_user_record(uid)
    if not rec:
        bot.send_message(
            message.chat.id, f"⚠️ `{uid}` আইডির কোনো ইউজার ডাটাবেজে পাওয়া যায়নি।"
        )
        return

    slots = get_active_plan_slots(uid)
    now = time.time()
    exp_val = float(rec.get("expiry", 0) or 0)
    if slots:
        max_exp = max(float(s.get("expiry", 0)) for s in slots)
        exp_txt = _format_remaining_time(max_exp - now)
    elif exp_val > now:
        exp_txt = _format_remaining_time(exp_val - now)
    else:
        exp_txt = "মেয়াদ শেষ / নেই"

    running_list = []
    for fn in rec.get("files", []):
        pkey = f"{uid}_{fn}"
        is_run, _, _, _ = get_process_stats(pkey)
        running_list.append(f"`{fn}` ({'🟢 চালু' if is_run else '⏹ বন্ধ'})")

    slot_lines = ""
    if slots:
        slot_lines = "\n📦 **অ্যাক্টিভ স্লট:**\n" + "\n".join(
            f"  • {s['plan_name']} — {_format_remaining_time(float(s['expiry']) - now)} | বট: `{s.get('assigned_file') or 'খালি'}`"
            for s in slots
        )

    files_txt = ", ".join(running_list) if running_list else "নেই"
    ban_txt = "🚫 ব্যানড" if rec.get("banned") else "✅ সক্রিয়"
    uname_txt = f"@{rec['username']}" if rec.get("username") else "N/A"

    text = (
        f"🔎 **ইউজার তথ্য (`{uid}`)**\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"• ইউজারনেম: {uname_txt}\n"
        f"• স্ট্যাটাস: {ban_txt}\n"
        f"• প্ল্যান: **{rec.get('plan', 'Free')}**\n"
        f"• মেয়াদ: **{exp_txt}**\n"
        f"• ওয়ালেট ব্যালেন্স: **{_format_bdt(rec.get('wallet_balance', 0.0))}**\n"
        f"• মোট রেফার: **{rec.get('referral_count', 0)} জন**\n"
        f"• ফাইল/বটসমূহ: {files_txt}"
        f"{slot_lines}"
    )
    bot.send_message(message.chat.id, text, parse_mode="Markdown")


@bot.callback_query_handler(func=lambda call: call.data == "admin_broadcast")
def admin_broadcast_prompt(call):
    if not is_admin(call):
        bot.answer_callback_query(
            call.id, "শুধুমাত্র অ্যাডমিন এই বাটন ব্যবহার করতে পারবেন।", show_alert=True
        )
        return
    bot.answer_callback_query(call.id)
    msg = bot.send_message(
        call.message.chat.id,
        "📣 **ব্রডকাস্ট মেসেজ**\n"
        "সব ইউজারকে যে ঘোষণা বা আপডেট মেসেজ পাঠাতে চান তা লিখে পাঠান:",
        parse_mode="Markdown",
    )
    bot.register_next_step_handler(msg, admin_broadcast_step)


def admin_broadcast_step(message):
    if not is_admin(message):
        return
    bcast_txt = (message.text or "").strip()
    if not bcast_txt:
        bot.send_message(message.chat.id, "❌ খালি ব্রডকাস্ট মেসেজ পাঠানো যাবে না।")
        return

    with db_lock:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT user_id FROM users WHERE COALESCE(banned, 0) = 0")
        all_uids = [str(r["user_id"]) for r in cur.fetchall()]
        conn.close()

    sent_cnt = 0
    failed_cnt = 0
    formatted_msg = (
        f"📣 **অ্যাডমিন ঘোষণা / আপডেট**\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"{bcast_txt}"
    )
    for uid in all_uids:
        if not uid.isdigit():
            continue
        try:
            bot.send_message(int(uid), formatted_msg, parse_mode="Markdown")
            sent_cnt += 1
        except Exception:
            failed_cnt += 1

    bot.send_message(
        message.chat.id,
        f"✅ ব্রডকাস্ট সম্পন্ন হয়েছে!\n• সফলভাবে পৌঁছেছে: **{sent_cnt}** জনকে\n• ব্যর্থ/ব্লকড: **{failed_cnt}** জন",
        parse_mode="Markdown",
    )


def _build_payment_numbers_menu():
    nums = get_payment_numbers()
    markup = types.InlineKeyboardMarkup(row_width=1)
    markup.add(
        types.InlineKeyboardButton(
            f"📲 বিকাশ নম্বর পরিবর্তন ({nums['bkash']})",
            callback_data="set_pay_num|bkash",
        ),
        types.InlineKeyboardButton(
            f"📲 নগদ নম্বর পরিবর্তন ({nums['nagad']})",
            callback_data="set_pay_num|nagad",
        ),
        types.InlineKeyboardButton(
            f"📲 রকেট নম্বর পরিবর্তন ({nums['rocket']})",
            callback_data="set_pay_num|rocket",
        ),
    )
    text = (
        "💳 **বর্তমান পেমেন্ট নম্বরসমূহ:**\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"• **বিকাশ (bKash):** `{nums['bkash']}`\n"
        f"• **নগদ (Nagad):** `{nums['nagad']}`\n"
        f"• **রকেট (Rocket):** `{nums['rocket']}`\n\n"
        "যে নম্বরটি বসাতে বা পরিবর্তন করতে চান নিচ থেকে সেই বাটনে চাপুন:"
    )
    return text, markup


@bot.callback_query_handler(
    func=lambda call: call.data == "admin_payment_numbers"
)
def admin_payment_numbers_callback(call):
    if not is_admin(call):
        bot.answer_callback_query(
            call.id, "শুধুমাত্র অ্যাডমিন এই বাটন ব্যবহার করতে পারবেন।", show_alert=True
        )
        return
    bot.answer_callback_query(call.id)
    text, markup = _build_payment_numbers_menu()
    bot.send_message(
        call.message.chat.id, text, parse_mode="Markdown", reply_markup=markup
    )


@bot.callback_query_handler(
    func=lambda call: call.data.startswith("set_pay_num|")
)
def set_payment_number_prompt(call):
    if not is_admin(call):
        bot.answer_callback_query(
            call.id, "শুধুমাত্র অ্যাডমিন নম্বর পরিবর্তন করতে পারবেন।", show_alert=True
        )
        return

    method_key = call.data.split("|", 1)[1]
    if method_key not in {"bkash", "nagad", "rocket"}:
        bot.answer_callback_query(call.id, "সঠিক মাধ্যম পাওয়া যায়নি।")
        return

    method_label = PAYMENT_METHODS.get(method_key, method_key)
    current_num = get_payment_numbers().get(method_key, "")
    bot.answer_callback_query(call.id)
    msg = bot.send_message(
        call.message.chat.id,
        f"📲 **{method_label}**-এর নতুন নম্বরটি লিখুন (বর্তমান: `{current_num}`):",
        parse_mode="Markdown",
    )
    bot.register_next_step_handler(msg, save_payment_number_step, method_key)


def save_payment_number_step(message, method_key):
    if not is_admin(message):
        return
    new_num = (message.text or "").strip()
    if not new_num:
        bot.send_message(
            message.chat.id, "❌ খালি নম্বর গ্রহণযোগ্য নয়। আবার চেষ্টা করুন।"
        )
        return

    ok = set_payment_number(method_key, new_num)
    method_label = PAYMENT_METHODS.get(method_key, method_key)
    if ok:
        text, markup = _build_payment_numbers_menu()
        bot.send_message(
            message.chat.id,
            f"✅ **{method_label}** নম্বর আপডেট হয়ে `{new_num}` সেট হয়েছে!",
            parse_mode="Markdown",
        )
        bot.send_message(
            message.chat.id, text, parse_mode="Markdown", reply_markup=markup
        )
    else:
        bot.send_message(message.chat.id, "❌ নম্বর সেভ করা যায়নি।")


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
        req_type = req.get("req_type") or "plan"
        dep_amt = float(req.get("deposit_amount") or 0.0)
        if req_type == "deposit" or plan_key == "wallet_deposit":
            plan_name = f"ওয়ালেট ডিপোজিট ({_format_bdt(dep_amt)})"
        else:
            plan_name = plans.get(plan_key, {}).get("name", plan_key)
        proof_type = req.get("proof_type") or "Payment Proof"
        txid = req["txid"]
        photo_file_id = req.get("photo_file_id") or ""
        pm_key = req.get("payment_method") if "payment_method" in req else "bkash"
        pm_label = PAYMENT_METHODS.get(pm_key, pm_key or "bKash")

        msg_txt = (
            f"⏳ **পেন্ডিং পেমেন্ট রিকোয়েস্ট**\n"
            f"🆔 Request ID: `{req_id}`\n"
            f"👤 ইউজার: `{uid}` (@{uname})\n"
            f"📦 বিবরণ: **{plan_name}**\n"
            f"💳 মাধ্যম: **{pm_label}**\n"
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
        ram_warned_bots.discard(key)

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
                time.sleep(5)
            else:
                time.sleep(2)


init_db()
cleanup_expired_slots_and_sync_limits()
threading.Thread(target=run_web_server, daemon=True).start()
threading.Thread(target=self_keepalive_loop, daemon=True).start()
threading.Thread(target=expiry_monitor_loop, daemon=True).start()
auto_recover_active_bots(force_start_all=True)
start_polling_safely()
