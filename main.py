import json
import os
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

# ================= কনফিগারেশন =================
BOT_TOKEN = "9292821409:AAHIm7n-VsbbNETn2A3NLu0XQtmE6MCLaFg"
ADMIN_IDS = [9273670444]
ADMIN_USERNAME = "@Jihadvai607"

# পেমেন্ট তথ্য (প্রয়োজনে নিজের বিকাশ/নগদ/বাইনান্স তথ্য দিন)
PAYMENT_INFO = (
    "💳 **পেমেন্ট মাধ্যমসমূহ:**\n"
    "• **bKash / Nagad (Send Money):** `01XXXXXXXXX` (Personal)\n"
    "• **Binance Pay ID:** `YOUR_BINANCE_UID`\n\n"
    "পেমেন্ট করার পর **Transaction ID / Order ID** পাঠান।"
)
# ================================================

bot = telebot.TeleBot(BOT_TOKEN)

UPLOAD_DIR = "hosted_bots"
LOG_DIR = "bot_logs"
DB_FILE = "database.json"

os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(LOG_DIR, exist_ok=True)


def load_db():
    if not os.path.exists(DB_FILE):
        default_data = {
            "users": {},
            "plans": {
                "basic": {
                    "name": "Basic Plan",
                    "price": 1.0,
                    "limit": 2,
                    "ram_mb": 128,
                    "days": 30,
                },
                "vip": {
                    "name": "VIP Plan",
                    "price": 3.0,
                    "limit": 5,
                    "ram_mb": 256,
                    "days": 30,
                },
            },
            "used_txids": [],
            "pending_payments": {},
        }
        save_db(default_data)
        return default_data
    with open(DB_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
    data.setdefault("users", {})
    data.setdefault("plans", {})
    data.setdefault("used_txids", [])
    data.setdefault("pending_payments", {})
    return data


def save_db(data):
    with open(DB_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)


running_processes = {}


def is_admin(message):
    uid = message.from_user.id
    uname = (message.from_user.username or "").lower()
    return uid in ADMIN_IDS or (
        uname and uname == ADMIN_USERNAME.lstrip("@").lower()
    )


def ensure_user(db, message):
    user_id = str(message.from_user.id)
    admin_flag = is_admin(message)
    if user_id not in db["users"]:
        db["users"][user_id] = {
            "username": message.from_user.username or "",
            "plan": "Admin" if admin_flag else "Free",
            "limit": 9999 if admin_flag else 0,
            "ram_mb": 1024 if admin_flag else 128,
            "expiry": 9999999999 if admin_flag else 0,
            "files": [],
        }
        save_db(db)
    return db["users"][user_id]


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
    db = load_db()
    ensure_user(db, message)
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
    user_id = str(message.from_user.id)
    db = load_db()
    user = ensure_user(db, message)

    active = is_admin(message) or user.get("expiry", 0) > time.time()
    status = "✅ অ্যাক্টিভ" if active else "❌ মেয়াদ শেষ / প্ল্যান নেই"

    text = (
        f"👤 **আপনার প্রোফাইল তথ্য**\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🆔 ইউজার আইডি: `{user_id}`\n"
        f"📦 প্ল্যান: **{user.get('plan', 'Free')}**\n"
        f"📊 স্ট্যাটাস: {status}\n"
        f"📁 ফাইল লিমিট: {len(user.get('files', []))} / {user.get('limit', 0)} টি\n"
        f"💾 RAM লিমিট: {user.get('ram_mb', 128)} MB"
    )
    bot.send_message(message.chat.id, text, parse_mode="Markdown")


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


@bot.message_handler(func=lambda m: m.text == "💎 প্ল্যান কিনুন")
def view_plans(message):
    db = load_db()
    plans = db.get("plans", {})
    if not plans:
        bot.send_message(
            message.chat.id, "⚠️ বর্তমানে কোনো প্ল্যান সেট করা নেই।"
        )
        return

    markup = types.InlineKeyboardMarkup(row_width=1)
    for key, plan in plans.items():
        markup.add(
            types.InlineKeyboardButton(
                f"{plan['name']} - ${plan['price']} ({plan['limit']} বট / {plan['days']} দিন)",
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
    db = load_db()
    plan = db["plans"].get(plan_key)
    if not plan:
        return

    text = (
        f"💳 **প্ল্যান: {plan['name']}**\n"
        f"💰 মূল্য: **${plan['price']}** | 🤖 লিমিট: **{plan['limit']} বট** | ⏳ মেয়াদ: **{plan['days']} দিন**\n\n"
        f"{PAYMENT_INFO}"
    )
    msg = bot.send_message(call.message.chat.id, text, parse_mode="Markdown")
    bot.register_next_step_handler(msg, submit_txid, plan_key)


def submit_txid(message, plan_key):
    txid = (message.text or "").strip()
    user_id = str(message.from_user.id)
    db = load_db()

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
        "username": message.from_user.username or message.from_user.first_name,
        "plan_key": plan_key,
        "txid": txid,
    }
    save_db(db)

    bot.send_message(
        message.chat.id,
        "✅ আপনার পেমেন্ট রিকোয়েস্ট অ্যাডমিনের কাছে পাঠানো হয়েছে। অনুমোদন পেলে প্ল্যান চালু হবে।",
    )

    plan = db["plans"].get(plan_key, {})
    admin_msg = (
        f"🔔 **নতুন পেমেন্ট রিকোয়েস্ট**\n"
        f"👤 ইউজার: `{user_id}` (@{message.from_user.username or 'N/A'})\n"
        f"📦 প্ল্যান: **{plan.get('name', plan_key)}**\n"
        f"🧾 TxID: `{txid}`"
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
    plan_key = req["plan_key"]
    txid = req["txid"]
    plan = db["plans"].get(plan_key)

    if action == "approve_pay" and plan:
        db["used_txids"].append(txid)
        if uid not in db["users"]:
            db["users"][uid] = {
                "plan": "Free",
                "limit": 0,
                "ram_mb": 128,
                "expiry": 0,
                "files": [],
            }
        db["users"][uid]["plan"] = plan["name"]
        db["users"][uid]["limit"] = plan["limit"]
        db["users"][uid]["ram_mb"] = plan.get("ram_mb", 128)
        db["users"][uid]["expiry"] = time.time() + (plan["days"] * 86400)
        db["pending_payments"].pop(req_id, None)
        save_db(db)

        bot.edit_message_text(
            f"✅ Approved: `{txid}` for `{uid}`",
            call.message.chat.id,
            call.message.message_id,
            parse_mode="Markdown",
        )
        try:
            bot.send_message(
                int(uid),
                f"🎉 আপনার **{plan['name']}** প্ল্যান অ্যাক্টিভ করা হয়েছে!",
                parse_mode="Markdown",
            )
        except Exception:
            pass
    else:
        db["pending_payments"].pop(req_id, None)
        save_db(db)
        bot.edit_message_text(
            f"❌ Rejected: `{txid}` for `{uid}`",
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
    pending_cnt = len(db["pending_payments"])

    text = (
        f"⚙️ **অ্যাডমিন কন্ট্রোল প্যানেল**\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"👥 মোট ইউজার: {total_users} জন\n"
        f"🤖 চলমান বট: {active_bots} টি\n"
        f"⏳ পেন্ডিং পেমেন্ট: {pending_cnt} টি\n\n"
        f"নতুন প্ল্যান যোগ করতে:\n"
        f"`/addplan নাম | দাম | লিমিট | দিন`\n"
        f"উদাহরণ: `/addplan Pro Plan | 5 | 10 | 30`"
    )
    bot.send_message(message.chat.id, text, parse_mode="Markdown")


@bot.message_handler(commands=["addplan"])
def add_new_plan(message):
    if not is_admin(message):
        return
    try:
        parts = message.text.replace("/addplan ", "", 1).split("|")
        name = parts[0].strip()
        price = float(parts[1].strip())
        limit = int(parts[2].strip())
        days = int(parts[3].strip())

        db = load_db()
        key = name.lower().replace(" ", "_")
        db["plans"][key] = {
            "name": name,
            "price": price,
            "limit": limit,
            "ram_mb": 256,
            "days": days,
        }
        save_db(db)
        bot.send_message(
            message.chat.id,
            f"✅ নতুন প্ল্যান **{name}** যোগ করা হয়েছে।",
            parse_mode="Markdown",
        )
    except Exception:
        bot.send_message(
            message.chat.id,
            "❌ ফরম্যাট ভুল! লিখুন:\n`/addplan Pro Plan | 5 | 10 | 30`",
            parse_mode="Markdown",
        )


threading.Thread(target=run_web_server, daemon=True).start()
print("বট চালু হয়েছে...")
bot.infinity_polling(skip_pending=True)
