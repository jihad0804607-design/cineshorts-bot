import json
import os
import subprocess
import threading
import time
import urllib.error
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


def keep_alive_loop(interval_seconds=600):
    port = int(os.environ.get("PORT", 8080))
    external_url = (
        os.environ.get("KEEP_ALIVE_URL")
        or os.environ.get("RENDER_EXTERNAL_URL")
        or ""
    ).strip()
    target_url = (
        external_url.rstrip("/") + "/"
        if external_url
        else f"http://127.0.0.1:{port}/"
    )

    time.sleep(10)
    while True:
        try:
            req = urllib.request.Request(
                target_url, headers={"User-Agent": "KeepAliveBot/1.0"}
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                _ = resp.status
        except (urllib.error.URLError, TimeoutError, Exception):
            pass
        time.sleep(interval_seconds)


# =========================================================================

# ================= কনফিগারেশন =================
BOT_TOKEN = "9292821409:AAHIm7n-VsbbNETn2A3NLu0XQtmE6MCLaFg"
ADMIN_IDS = [9273670444]
ADMIN_USERNAME = "@Jihadvai607"

REFERRAL_START_BONUS = 10.0
REFERRAL_PAID_PLAN_BONUS = 20.0
MIN_WALLET_ADD_AMOUNT = 1.0
# ================================================

bot = telebot.TeleBot(BOT_TOKEN)

UPLOAD_DIR = "hosted_bots"
LOG_DIR = "bot_logs"
DB_FILE = "database.json"

os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(LOG_DIR, exist_ok=True)


def load_db():
    default_data = {
        "next_uid": 1001,
        "users": {},
        "plans": {
            "free": {
                "name": "Free Plan",
                "price": 0,
                "bots": 1,
                "duration": "1 ঘণ্টা",
                "type": "hours",
                "val": 1,
            },
            "1m": {
                "name": "1 Month Plan",
                "price": 300,
                "bots": 1,
                "duration": "30 দিন",
                "type": "days",
                "val": 30,
            },
            "2m": {
                "name": "2 Months Plan",
                "price": 400,
                "bots": 2,
                "duration": "60 দিন",
                "type": "days",
                "val": 60,
            },
            "3m": {
                "name": "3 Months Plan",
                "price": 600,
                "bots": 3,
                "duration": "90 দিন",
                "type": "days",
                "val": 90,
            },
        },
        "payment_numbers": {
            "bkash": "01XXXXXXXXX",
            "nagad": "01XXXXXXXXX",
            "rocket": "01XXXXXXXXX",
        },
        "used_txids": [],
        "pending_payments": {},
        "wallet_requests": {},
    }

    if not os.path.exists(DB_FILE):
        save_db(default_data)
        return default_data

    with open(DB_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)

    data.setdefault("next_uid", 1001)
    data.setdefault("users", {})
    data.setdefault("plans", default_data["plans"])
    data.setdefault("payment_numbers", default_data["payment_numbers"])
    for method in ["bkash", "nagad", "rocket"]:
        data["payment_numbers"].setdefault(method, "01XXXXXXXXX")
    data.setdefault("used_txids", [])
    data.setdefault("pending_payments", {})
    data.setdefault("wallet_requests", {})
    return data


def save_db(data):
    with open(DB_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)


running_processes = {}
BOT_USERNAME_CACHE = None


def get_bot_username():
    global BOT_USERNAME_CACHE
    if not BOT_USERNAME_CACHE:
        try:
            me = bot.get_me()
            BOT_USERNAME_CACHE = me.username or ""
        except Exception:
            BOT_USERNAME_CACHE = ""
    return BOT_USERNAME_CACHE


def is_admin(message):
    uid = message.from_user.id
    uname = (message.from_user.username or "").lower()
    return uid in ADMIN_IDS or (
        uname and uname == ADMIN_USERNAME.lstrip("@").lower()
    )


def ensure_user(db, message):
    user_id = str(message.from_user.id)
    admin_flag = is_admin(message)
    updated = False

    if user_id not in db["users"]:
        custom_id = db.get("next_uid", 1001)
        db["next_uid"] = custom_id + 1
        db["users"][user_id] = {
            "custom_id": custom_id,
            "username": message.from_user.username or "",
            "balance": 0.0,
            "plan": "Admin" if admin_flag else "Free",
            "limit": 9999 if admin_flag else 0,
            "ram_mb": 1024 if admin_flag else 128,
            "expiry": 9999999999 if admin_flag else 0,
            "files": [],
            "referred_by": None,
            "ref_count": 0,
            "paid_ref_bonus_given": False,
        }
        updated = True
    else:
        udata = db["users"][user_id]
        if "custom_id" not in udata:
            custom_id = db.get("next_uid", 1001)
            db["next_uid"] = custom_id + 1
            udata["custom_id"] = custom_id
            updated = True
        if "balance" not in udata:
            udata["balance"] = 0.0
            updated = True
        if "referred_by" not in udata:
            udata["referred_by"] = None
            updated = True
        if "ref_count" not in udata:
            udata["ref_count"] = 0
            updated = True
        if "paid_ref_bonus_given" not in udata:
            udata["paid_ref_bonus_given"] = False
            updated = True

    if updated:
        save_db(db)
    return db["users"][user_id]


def find_user_by_ref_code(db, code):
    code_clean = (code or "").strip()
    if not code_clean:
        return None
    for uid, udata in db.get("users", {}).items():
        if str(udata.get("custom_id")) == code_clean or uid == code_clean:
            return uid
    return None


def credit_paid_referral_bonus(db, referred_uid, plan):
    if not plan or float(plan.get("price", 0)) <= 0:
        return

    referred_user = db.get("users", {}).get(referred_uid)
    if not referred_user:
        return

    if referred_user.get("paid_ref_bonus_given"):
        return

    referrer_uid = referred_user.get("referred_by")
    if not referrer_uid or referrer_uid not in db.get("users", {}):
        return

    referrer_user = db["users"][referrer_uid]
    referrer_user["balance"] = (
        float(referrer_user.get("balance", 0.0)) + REFERRAL_PAID_PLAN_BONUS
    )
    referred_user["paid_ref_bonus_given"] = True

    try:
        bot.send_message(
            int(referrer_uid),
            f"🎉 আপনার রেফার করা ইউজার একটি পেইড প্ল্যান (**{plan.get('name', 'Paid Plan')}**) কিনেছেন!\n"
            f"💰 অতিরিক্ত রেফার বোনাস হিসেবে আপনার ওয়ালেটে **{REFERRAL_PAID_PLAN_BONUS:g} ৳** যোগ হয়েছে।\n"
            f"💵 বর্তমান ব্যালেন্স: **{referrer_user['balance']} ৳**",
            parse_mode="Markdown",
        )
    except Exception:
        pass


def main_menu(message):
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    markup.add(
        types.KeyboardButton("📤 ফাইল আপলোড করুন"),
        types.KeyboardButton("📂 আমার ফাইলসমূহ"),
        types.KeyboardButton("💎 প্ল্যান কিনুন"),
        types.KeyboardButton("💰 ওয়ালেট / টাকা অ্যাড"),
        types.KeyboardButton("🤝 রেফার করুন"),
        types.KeyboardButton("👤 প্রোফাইল"),
        types.KeyboardButton("📊 সার্ভার স্ট্যাটাস"),
        types.KeyboardButton("📞 অ্যাডমিন সাপোর্ট"),
    )
    if is_admin(message):
        markup.add(types.KeyboardButton("⚙️ অ্যাডমিন প্যানেল"))
    return markup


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


@bot.message_handler(commands=["start"])
def send_welcome(message):
    tg_id = str(message.from_user.id)
    db = load_db()
    is_new_user = tg_id not in db.get("users", {})
    user = ensure_user(db, message)

    parts = (message.text or "").strip().split()
    if len(parts) > 1 and is_new_user and not user.get("referred_by"):
        ref_code = parts[1].strip()
        referrer_uid = find_user_by_ref_code(db, ref_code)
        if referrer_uid and referrer_uid != tg_id:
            user["referred_by"] = referrer_uid
            referrer_user = db["users"][referrer_uid]
            referrer_user["ref_count"] = int(referrer_user.get("ref_count", 0)) + 1
            referrer_user["balance"] = (
                float(referrer_user.get("balance", 0.0)) + REFERRAL_START_BONUS
            )
            save_db(db)

            try:
                bot.send_message(
                    int(referrer_uid),
                    f"🎉 নতুন ইউজার আপনার রেফার লিঙ্ক থেকে `/start` করেছেন!\n"
                    f"💰 রেফার বোনাস হিসেবে আপনার ওয়ালেটে **{REFERRAL_START_BONUS:g} ৳** যোগ হয়েছে।\n"
                    f"💵 বর্তমান ব্যালেন্স: **{referrer_user['balance']} ৳**",
                    parse_mode="Markdown",
                )
            except Exception:
                pass

    text = (
        f"স্বাগতম **{message.from_user.first_name}**! 👋\n"
        f"🆔 আপনার ইউজার আইডি: `{user['custom_id']}`\n"
        f"💰 ওয়ালেট ব্যালেন্স: **{user.get('balance', 0)} ৳**\n\n"
        "এটি একটি ২৪/৭ পাইথন টেলিগ্রাম বট হোস্টিং সিস্টেম।\n"
        "আপনার `.py` বট ফাইল আপলোড করে সহজেই পরিচালনা করতে পারবেন।"
    )
    bot.send_message(
        message.chat.id, text, parse_mode="Markdown", reply_markup=main_menu(message)
    )


@bot.message_handler(func=lambda m: m.text == "🤝 রেফার করুন")
def referral_menu(message):
    db = load_db()
    user = ensure_user(db, message)
    bot_uname = get_bot_username()
    ref_code = user["custom_id"]
    ref_link = (
        f"https://t.me/{bot_uname}?start={ref_code}"
        if bot_uname
        else f"/start {ref_code}"
    )

    text = (
        f"🤝 **রেফারেল সিস্টেম ও বোনাস নিয়ম**\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🔗 আপনার রেফার লিঙ্ক:\n`{ref_link}`\n"
        f"👥 মোট রেফার: **{user.get('ref_count', 0)} জন**\n\n"
        f"📌 **বোনাসের নিয়মাবলি:**\n"
        f"• আপনার লিঙ্ক থেকে নতুন কেউ বটে ঢুকে `/start` করলে যাকে রেফার করবেন (আপনি রেফারার) শুধু **{REFERRAL_START_BONUS:g} টাকা** বোনাস পাবেন।\n"
        f"• আপনার রেফারে যুক্ত হওয়া ইউজার যদি কোনো **পেইড প্ল্যান** কেনেন (ফ্রি প্ল্যান কিনলে হবে না), তাহলে প্রতি রেফারে অতিরিক্ত **{REFERRAL_PAID_PLAN_BONUS:g} টাকা** করে দেওয়া হবে।"
    )
    bot.send_message(message.chat.id, text, parse_mode="Markdown")


@bot.message_handler(func=lambda m: m.text == "👤 প্রোফাইল")
def profile(message):
    tg_id = str(message.from_user.id)
    db = load_db()
    user = ensure_user(db, message)

    active = is_admin(message) or user.get("expiry", 0) > time.time()
    status = "✅ অ্যাক্টিভ" if active else "❌ মেয়াদ শেষ / প্ল্যান নেই"

    text = (
        f"👤 **আপনার প্রোফাইল তথ্য**\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🆔 ইউজার আইডি: `{user.get('custom_id', tg_id)}`\n"
        f"🔗 টেলিগ্রাম আইডি: `{tg_id}`\n"
        f"💰 ওয়ালেট ব্যালেন্স: **{user.get('balance', 0)} ৳**\n"
        f"📦 প্ল্যান: **{user.get('plan', 'Free')}**\n"
        f"📊 স্ট্যাটাস: {status}\n"
        f"📁 ফাইল লিমিট: {len(user.get('files', []))} / {user.get('limit', 0)} টি\n"
        f"💾 RAM লিমিট: {user.get('ram_mb', 128)} MB"
    )
    bot.send_message(message.chat.id, text, parse_mode="Markdown")


# ================= ওয়ালেট সিস্টেম (টাকা অ্যাড করা) =================
@bot.message_handler(func=lambda m: m.text == "💰 ওয়ালেট / টাকা অ্যাড")
def wallet_menu(message):
    db = load_db()
    user = ensure_user(db, message)

    markup = types.InlineKeyboardMarkup(row_width=3)
    markup.add(
        types.InlineKeyboardButton("বিকাশ (bKash)", callback_data="addbal|bkash"),
        types.InlineKeyboardButton("নগদ (Nagad)", callback_data="addbal|nagad"),
        types.InlineKeyboardButton("রকেট (Rocket)", callback_data="addbal|rocket"),
    )
    text = (
        f"💰 **আপনার ওয়ালেট**\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🆔 ইউজার আইডি: `{user['custom_id']}`\n"
        f"💵 বর্তমান ব্যালেন্স: **{user.get('balance', 0)} ৳**\n"
        f"📥 অ্যাড লিমিট: **১ ৳ থেকে আনলিমিটেড** (সব মাধ্যমে Send Money)\n\n"
        "ওয়ালেটে টাকা জমা রাখতে নিচের যেকোনো একটি পেমেন্ট মাধ্যম সিলেক্ট করুন:"
    )
    bot.send_message(
        message.chat.id, text, parse_mode="Markdown", reply_markup=markup
    )


@bot.callback_query_handler(func=lambda call: call.data.startswith("addbal|"))
def select_wallet_method(call):
    _, method = call.data.split("|", 1)
    db = load_db()
    numbers = db.get("payment_numbers", {})
    number = numbers.get(method, "01XXXXXXXXX")
    method_labels = {
        "bkash": "বিকাশ (bKash)",
        "nagad": "নগদ (Nagad)",
        "rocket": "রকেট (Rocket)",
    }
    label = method_labels.get(method, method.upper())

    text = (
        f"💳 **পেমেন্ট মাধ্যম: {label} (Send Money)**\n"
        f"📱 নম্বর (Send Money): `{number}`\n"
        f"💵 লিমিট: **১ ৳ থেকে আনলিমিটেড**\n\n"
        "উপরের নম্বরে Send Money করার পর আপনি কত টাকা (৳) পাঠিয়েছেন তা লিখুন (যেমন: `1`, `50` বা `500`):"
    )
    msg = bot.send_message(call.message.chat.id, text, parse_mode="Markdown")
    bot.register_next_step_handler(msg, enter_wallet_amount, method)


def enter_wallet_amount(message, method):
    raw_amount = (message.text or "").strip()
    try:
        amount = float(raw_amount)
        if amount < MIN_WALLET_ADD_AMOUNT:
            raise ValueError("Amount below minimum")
    except ValueError:
        bot.send_message(
            message.chat.id,
            f"❌ কমপক্ষে **{MIN_WALLET_ADD_AMOUNT:g} ৳** বা তার বেশি যেকোনো টাকার পরিমাণ লিখুন (যেমন: `1`, `50` বা `500`)। আবার চেষ্টা করুন।",
            parse_mode="Markdown",
        )
        return

    msg = bot.send_message(
        message.chat.id,
        f"🧾 আপনি **{amount:g} ৳** অ্যাড করতে চাচ্ছেন।\nএবার আপনার পেমেন্টের **Transaction ID (TxID)** পাঠান:",
        parse_mode="Markdown",
    )
    bot.register_next_step_handler(msg, submit_wallet_txid, method, amount)


def submit_wallet_txid(message, method, amount):
    txid = (message.text or "").strip()
    tg_id = str(message.from_user.id)
    db = load_db()
    user = ensure_user(db, message)

    if len(txid) < 6:
        bot.send_message(
            message.chat.id, "❌ সঠিক Transaction / Order ID দিন।"
        )
        return

    if txid in db["used_txids"]:
        bot.send_message(
            message.chat.id, "❌ এই Transaction ID ইতিমধ্যে ব্যবহৃত হয়েছে।"
        )
        return

    req_id = f"w_{tg_id}_{int(time.time())}"
    db["wallet_requests"][req_id] = {
        "user_id": tg_id,
        "custom_id": user["custom_id"],
        "username": message.from_user.username or message.from_user.first_name,
        "method": method,
        "amount": amount,
        "txid": txid,
    }
    save_db(db)

    bot.send_message(
        message.chat.id,
        f"✅ আপনার **{amount:g} ৳** ওয়ালেট অ্যাড রিকোয়েস্ট অ্যাডমিনের কাছে পাঠানো হয়েছে।\nঅ্যাডমিন অনুমোদন (✅) দিলেই স্বয়ংক্রিয়ভাবে আপনার ওয়ালেটে টাকা যোগ হয়ে যাবে।",
        parse_mode="Markdown",
    )

    admin_msg = (
        f"💰 **নতুন ওয়ালেট ব্যালেন্স রিকোয়েস্ট**\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🆔 ইউজার আইডি: `{user['custom_id']}` (TG: `{tg_id}`)\n"
        f"👤 নাম/ইউজার: @{message.from_user.username or 'N/A'}\n"
        f"💵 টাকার পরিমাণ: **{amount:g} ৳**\n"
        f"💳 মাধ্যম: **{method.upper()} (Send Money)**\n"
        f"🧾 TxID: `{txid}`"
    )
    markup = types.InlineKeyboardMarkup()
    markup.add(
        types.InlineKeyboardButton("✅", callback_data=f"app_wal|{req_id}"),
        types.InlineKeyboardButton("❌", callback_data=f"rej_wal|{req_id}"),
    )
    for aid in ADMIN_IDS:
        try:
            bot.send_message(
                aid, admin_msg, parse_mode="Markdown", reply_markup=markup
            )
        except Exception:
            pass


@bot.callback_query_handler(
    func=lambda call: call.data.startswith(("app_wal|", "rej_wal|"))
)
def handle_wallet_approval(call):
    if not is_admin(call):
        bot.answer_callback_query(
            call.id, "শুধুমাত্র অ্যাডমিন অনুমোদন করতে পারবেন।", show_alert=True
        )
        return

    action, req_id = call.data.split("|", 1)
    db = load_db()
    req = db["wallet_requests"].get(req_id)
    if not req:
        bot.answer_callback_query(
            call.id, "রিকোয়েস্টটি পাওয়া যায়নি বা আগেই প্রসেস হয়েছে।"
        )
        return

    uid = req["user_id"]
    custom_id = req.get("custom_id", uid)
    amount = float(req["amount"])
    txid = req["txid"]

    if action == "app_wal":
        db["used_txids"].append(txid)
        if uid not in db["users"]:
            db["users"][uid] = {
                "custom_id": custom_id,
                "balance": 0.0,
                "plan": "Free",
                "limit": 0,
                "ram_mb": 128,
                "expiry": 0,
                "files": [],
                "referred_by": None,
                "ref_count": 0,
                "paid_ref_bonus_given": False,
            }

        current_bal = float(db["users"][uid].get("balance", 0.0))
        new_bal = current_bal + amount
        db["users"][uid]["balance"] = new_bal
        db["wallet_requests"].pop(req_id, None)
        save_db(db)

        bot.edit_message_text(
            f"✅ অনুমোদিত! ইউজার আইডি `{custom_id}` এর ওয়ালেটে **{amount:g} ৳** যোগ করা হয়েছে।\n🧾 TxID: `{txid}`",
            call.message.chat.id,
            call.message.message_id,
            parse_mode="Markdown",
        )
        try:
            bot.send_message(
                int(uid),
                f"🎉 আপনার ওয়ালেটে **{amount:g} ৳** সফলভাবে যোগ হয়েছে!\n💰 বর্তমান ওয়ালেট ব্যালেন্স: **{new_bal} ৳**",
                parse_mode="Markdown",
            )
        except Exception:
            pass
    else:
        db["wallet_requests"].pop(req_id, None)
        save_db(db)
        bot.edit_message_text(
            f"❌ বাতিল করা হয়েছে! ইউজার আইডি `{custom_id}` এর **{amount:g} ৳** রিকোয়েস্ট রিজেক্ট করা হলো।\n🧾 TxID: `{txid}`",
            call.message.chat.id,
            call.message.message_id,
            parse_mode="Markdown",
        )
        try:
            bot.send_message(
                int(uid),
                f"❌ আপনার **{amount:g} ৳** ওয়ালেট অ্যাড রিকোয়েস্ট (`{txid}`) বাতিল করা হয়েছে।",
                parse_mode="Markdown",
            )
        except Exception:
            pass


# ====================================================================


@bot.message_handler(func=lambda m: m.text == "📊 সার্ভার স্ট্যাটাস")
def server_status(message):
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
    db = load_db()
    user = ensure_user(db, message)

    if not is_admin(message):
        if user.get("expiry", 0) < time.time():
            bot.send_message(
                message.chat.id,
                "❌ আপনার কোনো অ্যাক্টিভ প্ল্যান নেই! প্রথমে **'💎 প্ল্যান কিনুন'** থেকে একটি প্ল্যান নিন।",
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
    if not message.document:
        bot.send_message(
            message.chat.id,
            "❌ দয়া করে একটি ডকুমেন্ট ফাইল (`.py`) পাঠান।",
            parse_mode="Markdown",
        )
        return

    file_name = message.document.file_name or ""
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

    db = load_db()
    user = ensure_user(db, message)
    if file_name not in user["files"]:
        user["files"].append(file_name)
        save_db(db)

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
    user_id = str(message.from_user.id)
    db = load_db()
    files = ensure_user(db, message).get("files", [])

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

        db = load_db()
        user_files = db.get("users", {}).get(user_id, {}).get("files", [])
        if file_name in user_files:
            user_files.remove(file_name)
            save_db(db)

        bot.edit_message_text(
            f"🗑 `{file_name}` ডিলিট করা হয়েছে।",
            call.message.chat.id,
            call.message.message_id,
            parse_mode="Markdown",
        )


# ================= নতুন প্ল্যান সিস্টেম (আলাদা আলাদা মেসেজ ও ওয়ালেট পেমেন্টসহ) =================
@bot.message_handler(func=lambda m: m.text == "💎 প্ল্যান কিনুন")
def view_plans(message):
    db = load_db()
    ensure_user(db, message)
    plans = db.get("plans", {})
    if not plans:
        bot.send_message(
            message.chat.id, "⚠️ বর্তমানে কোনো প্ল্যান সেট করা নেই।"
        )
        return

    for key, plan in plans.items():
        icon = "🎁" if plan["price"] == 0 else "💎"
        markup = types.InlineKeyboardMarkup(row_width=2)
        if plan["price"] == 0:
            markup.add(
                types.InlineKeyboardButton(
                    "🎁 ফ্রি অ্যাক্টিভ করুন", callback_data=f"paymethod|{key}|wallet"
                )
            )
        else:
            markup.add(
                types.InlineKeyboardButton(
                    "💰 ওয়ালেট ব্যালেন্স দিয়ে কিনুন",
                    callback_data=f"paymethod|{key}|wallet",
                )
            )
            markup.add(
                types.InlineKeyboardButton(
                    "বিকাশ (bKash)", callback_data=f"paymethod|{key}|bkash"
                ),
                types.InlineKeyboardButton(
                    "নগদ (Nagad)", callback_data=f"paymethod|{key}|nagad"
                ),
                types.InlineKeyboardButton(
                    "রকেট (Rocket)", callback_data=f"paymethod|{key}|rocket"
                ),
            )
        text = (
            f"{icon} **প্ল্যান: {plan['name']}**\n"
            f"💰 মূল্য: {plan['price']} ৳ | 🤖 লিমিট: {plan['bots']} বট | ⏳ মেয়াদ: {plan['duration']}\n\n"
            "নিচের যেকোনো একটি মাধ্যম সিলেক্ট করুন:"
        )
        bot.send_message(
            message.chat.id, text, parse_mode="Markdown", reply_markup=markup
        )


@bot.callback_query_handler(func=lambda call: call.data.startswith("paymethod|"))
def select_payment_method(call):
    _, plan_key, method = call.data.split("|", 2)
    tg_id = str(call.from_user.id)
    db = load_db()
    plan = db["plans"].get(plan_key)
    if not plan:
        return

    # ওয়ালেট ব্যালেন্স বা ফ্রি প্ল্যানের মাধ্যমে সরাসরি কেনা
    if method == "wallet":
        user = db["users"].get(tg_id)
        if not user:
            bot.answer_callback_query(call.id, "প্রথমে /start দিন।")
            return

        price = float(plan["price"])
        balance = float(user.get("balance", 0.0))

        if balance < price:
            bot.answer_callback_query(
                call.id,
                f"ওয়ালেটে পর্যাপ্ত ব্যালেন্স নেই! (আছে: {balance} ৳, প্রয়োজন: {price} ৳)",
                show_alert=True,
            )
            return

        user["balance"] = balance - price
        duration_type = plan.get("type", "days")
        val = plan.get("val", 30)
        seconds_to_add = (
            (val * 3600) if duration_type == "hours" else (val * 86400)
        )
        user["plan"] = plan["name"]
        user["limit"] = plan["bots"]
        user["ram_mb"] = 256
        user["expiry"] = time.time() + seconds_to_add
        credit_paid_referral_bonus(db, tg_id, plan)
        save_db(db)

        bot.send_message(
            call.message.chat.id,
            f"🎉 অভিনন্দন! আপনার **{plan['name']}** সফলভাবে চালু হয়েছে!\n"
            f"💰 অবশিষ্ট ওয়ালেট ব্যালেন্স: **{user['balance']} ৳**",
            parse_mode="Markdown",
        )
        return

    # সরাসরি মোবাইল ব্যাংকিংয়ে পেমেন্ট (Send Money)
    numbers = db.get("payment_numbers", {})
    number = numbers.get(method, "01XXXXXXXXX")
    method_labels = {
        "bkash": "বিকাশ (bKash)",
        "nagad": "নগদ (Nagad)",
        "rocket": "রকেট (Rocket)",
    }
    label = method_labels.get(method, method.upper())

    text = (
        f"💳 **পেমেন্ট মাধ্যম: {label} (Send Money)**\n"
        f"📦 প্ল্যান: **{plan['name']}** — মূল্য: **{plan['price']} ৳**\n"
        f"📱 নম্বর (Send Money): `{number}`\n\n"
        "Send Money সম্পন্ন করার পর **Transaction ID / Order ID** পাঠান:"
    )
    msg = bot.send_message(call.message.chat.id, text, parse_mode="Markdown")
    bot.register_next_step_handler(msg, submit_txid, plan_key, method)


def submit_txid(message, plan_key, method="bkash"):
    txid = (message.text or "").strip()
    user_id = str(message.from_user.id)
    db = load_db()
    user = ensure_user(db, message)

    if len(txid) < 6:
        bot.send_message(
            message.chat.id, "❌ সঠিক Transaction / Order ID দিন।"
        )
        return

    if txid in db["used_txids"]:
        bot.send_message(
            message.chat.id, "❌ এই Transaction ID ইতিমধ্যে ব্যবহৃত হয়েছে।"
        )
        return

    req_id = f"{user_id}_{int(time.time())}"
    db["pending_payments"][req_id] = {
        "user_id": user_id,
        "custom_id": user["custom_id"],
        "username": message.from_user.username or message.from_user.first_name,
        "plan_key": plan_key,
        "method": method,
        "txid": txid,
    }
    save_db(db)

    bot.send_message(
        message.chat.id,
        "✅ আপনার পেমেন্ট রিকোয়েস্ট অ্যাডমিনের কাছে পাঠানো হয়েছে। অনুমোদন পেলে প্ল্যান চালু হবে।",
    )

    plan = db["plans"].get(plan_key, {})
    admin_msg = (
        f"🔔 **নতুন প্ল্যান পেমেন্ট রিকোয়েস্ট**\n"
        f"🆔 ইউজার আইডি: `{user['custom_id']}` (TG: `{user_id}`)\n"
        f"📦 প্ল্যান: **{plan.get('name', plan_key)}**\n"
        f"💳 মাধ্যম: **{method.upper()} (Send Money)**\n"
        f"🧾 TxID: `{txid}`"
    )
    markup = types.InlineKeyboardMarkup()
    markup.add(
        types.InlineKeyboardButton("✅", callback_data=f"approve_pay|{req_id}"),
        types.InlineKeyboardButton("❌", callback_data=f"reject_pay|{req_id}"),
    )
    for aid in ADMIN_IDS:
        try:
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
    db = load_db()
    req = db["pending_payments"].get(req_id)
    if not req:
        bot.answer_callback_query(
            call.id, "রিকোয়েস্টটি পাওয়া যায়নি বা আগেই প্রসেস হয়েছে।"
        )
        return

    uid = req["user_id"]
    custom_id = req.get("custom_id", uid)
    plan_key = req["plan_key"]
    txid = req["txid"]
    plan = db["plans"].get(plan_key)

    if action == "approve_pay" and plan:
        db["used_txids"].append(txid)
        if uid not in db["users"]:
            db["users"][uid] = {
                "custom_id": custom_id,
                "balance": 0.0,
                "plan": "Free",
                "limit": 0,
                "ram_mb": 128,
                "expiry": 0,
                "files": [],
                "referred_by": None,
                "ref_count": 0,
                "paid_ref_bonus_given": False,
            }

        duration_type = plan.get("type", "days")
        val = plan.get("val", 30)
        seconds_to_add = (
            (val * 3600) if duration_type == "hours" else (val * 86400)
        )
        new_expiry = time.time() + seconds_to_add

        db["users"][uid]["plan"] = plan["name"]
        db["users"][uid]["limit"] = plan["bots"]
        db["users"][uid]["ram_mb"] = 256
        db["users"][uid]["expiry"] = new_expiry
        db["pending_payments"].pop(req_id, None)
        credit_paid_referral_bonus(db, uid, plan)
        save_db(db)

        bot.edit_message_text(
            f"✅ Approved: `{txid}` (ইউজার আইডি: `{custom_id}`)",
            call.message.chat.id,
            call.message.message_id,
            parse_mode="Markdown",
        )
        try:
            bot.send_message(
                int(uid),
                f"🎉 আপনার **{plan['name']}** প্ল্যান অ্যাক্টিভ করা হয়েছে! মেয়াদের সময় বৃদ্ধি করা হলো।",
                parse_mode="Markdown",
            )
        except Exception:
            pass
    else:
        db["pending_payments"].pop(req_id, None)
        save_db(db)
        bot.edit_message_text(
            f"❌ Rejected: `{txid}` (ইউজার আইডি: `{custom_id}`)",
            call.message.chat.id,
            call.message.message_id,
            parse_mode="Markdown",
        )
        try:
            bot.send_message(
                int(uid), f"❌ আপনার পেমেন্ট রিকোয়েস্ট (`{txid}`) বাতিল করা হয়েছে।"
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
    db = load_db()
    total_users = len(db["users"])
    active_bots = sum(1 for p in running_processes.values() if p.poll() is None)
    pending_cnt = len(db["pending_payments"]) + len(db["wallet_requests"])
    nums = db.get("payment_numbers", {})

    plans_lines = []
    for key, p in db.get("plans", {}).items():
        plans_lines.append(f"• `{key}` ({p['name']}): **{p['price']} ৳**")
    plans_summary = "\n".join(plans_lines) if plans_lines else "কোনো প্ল্যান নেই"

    text = (
        f"⚙️ **অ্যাডমিন কন্ট্রোল প্যানেল**\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"👥 মোট ইউজার: {total_users} জন\n"
        f"🤖 চলমান বট: {active_bots} টি\n"
        f"⏳ পেন্ডিং রিকোয়েস্ট: {pending_cnt} টি\n\n"
        f"📱 **বর্তমান পেমেন্ট নম্বরসমূহ (Send Money):**\n"
        f"• বিকাশ: `{nums.get('bkash', '01XXXXXXXXX')}`\n"
        f"• নগদ: `{nums.get('nagad', '01XXXXXXXXX')}`\n"
        f"• রকেট: `{nums.get('rocket', '01XXXXXXXXX')}`\n\n"
        f"💎 **বর্তমান প্ল্যানের দাম:**\n{plans_summary}\n\n"
        f"🛠 **অ্যাডমিন কমান্ডসমূহ:**\n"
        f"1️⃣ নম্বর বদলাতে:\n"
        f"`/setpay bkash 017XXXXXXXX`\n"
        f"`/setpay nagad 018XXXXXXXX`\n"
        f"`/setpay rocket 019XXXXXXXX`\n\n"
        f"2️⃣ প্ল্যানের দাম বদলাতে (যেমন: `free`, `1m`, `2m`, `3m`):\n"
        f"`/editprice 1m 350`\n\n"
        f"3️⃣ ইউজারের ওয়ালেটে সরাসরি ব্যালেন্স দিতে (ইউজার আইডি দিয়ে):\n"
        f"`/addbal 1001 500`"
    )
    bot.send_message(message.chat.id, text, parse_mode="Markdown")


@bot.message_handler(commands=["addbal"])
def admin_add_balance(message):
    if not is_admin(message):
        return
    try:
        parts = message.text.strip().split()
        if len(parts) < 3:
            raise ValueError("Invalid args")
        target_id = parts[1].strip()
        amount = float(parts[2].strip())

        db = load_db()
        found_uid = None
        for uid, udata in db.get("users", {}).items():
            if str(udata.get("custom_id")) == target_id or uid == target_id:
                found_uid = uid
                break

        if not found_uid:
            bot.send_message(
                message.chat.id,
                f"❌ `{target_id}` আইডির কোনো ইউজার পাওয়া যায়নি।",
                parse_mode="Markdown",
            )
            return

        db["users"][found_uid]["balance"] = (
            float(db["users"][found_uid].get("balance", 0.0)) + amount
        )
        save_db(db)
        new_bal = db["users"][found_uid]["balance"]

        bot.send_message(
            message.chat.id,
            f"✅ ইউজার আইডি `{target_id}` এর ওয়ালেটে **{amount:g} ৳** যোগ করা হয়েছে। নতুন ব্যালেন্স: **{new_bal} ৳**",
            parse_mode="Markdown",
        )
    except Exception:
        bot.send_message(
            message.chat.id,
            "❌ সঠিক ফরম্যাট লিখুন:\n`/addbal 1001 500`",
            parse_mode="Markdown",
        )


@bot.message_handler(commands=["setpay"])
def set_payment_number(message):
    if not is_admin(message):
        return
    try:
        parts = message.text.strip().split()
        if len(parts) < 3:
            raise ValueError("Invalid args")
        method = parts[1].lower().strip()
        number = parts[2].strip()

        if method not in ("bkash", "nagad", "rocket"):
            bot.send_message(
                message.chat.id,
                "❌ মেথড শুধু `bkash`, `nagad` অথবা `rocket` হতে হবে।",
                parse_mode="Markdown",
            )
            return

        db = load_db()
        db.setdefault("payment_numbers", {})
        db["payment_numbers"][method] = number
        save_db(db)

        bot.send_message(
            message.chat.id,
            f"✅ **{method.upper()}** নম্বর আপডেট হয়ে `{number}` সেট হয়েছে।",
            parse_mode="Markdown",
        )
    except Exception:
        bot.send_message(
            message.chat.id,
            "❌ সঠিক ফরম্যাট লিখুন:\n`/setpay bkash 017XXXXXXXX`",
            parse_mode="Markdown",
        )


@bot.message_handler(commands=["editprice"])
def edit_plan_price(message):
    if not is_admin(message):
        return
    try:
        parts = message.text.strip().split()
        if len(parts) < 3:
            raise ValueError("Invalid args")
        plan_key = parts[1].lower().strip()
        new_price = float(parts[2].strip())

        db = load_db()
        if plan_key not in db.get("plans", {}):
            available = ", ".join(f"`{k}`" for k in db.get("plans", {}).keys())
            bot.send_message(
                message.chat.id,
                f"❌ `{plan_key}` নামে কোনো প্ল্যান পাওয়া যায়নি। উপলব্ধ প্ল্যান: {available}",
                parse_mode="Markdown",
            )
            return

        db["plans"][plan_key]["price"] = new_price
        save_db(db)
        plan_name = db["plans"][plan_key]["name"]

        bot.send_message(
            message.chat.id,
            f"✅ **{plan_name}** (`{plan_key}`) এর নতুন দাম **{new_price:g} ৳** সেট করা হয়েছে।",
            parse_mode="Markdown",
        )
    except Exception:
        bot.send_message(
            message.chat.id,
            "❌ সঠিক ফরম্যাট লিখুন:\n`/editprice 1m 300`",
            parse_mode="Markdown",
        )


threading.Thread(target=run_web_server, daemon=True).start()
threading.Thread(target=keep_alive_loop, args=(600,), daemon=True).start()
print("বট চালু হয়েছে...")
bot.infinity_polling(skip_pending=True)
