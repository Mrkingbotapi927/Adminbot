import telebot
from telebot import types
import os
import sqlite3
import shutil
import time
import threading
from datetime import datetime, timedelta
import re
import subprocess
import signal
import psutil
from dateutil import parser

# ---------------- CONFIGURATION ----------------
API_TOKEN = '8051656446:AAGD5PuoQLQCj4v0oYd4eJkTXFkuNGnkmF4'  # اپنا ٹوکن یہاں لکھیں
SUPER_OWNER_ID = 8382316368         # اپنی (Super Owner) آئی ڈی لکھیں

# --- SYSTEM PATHS ---
DATA_DIR = "/app/data"
os.makedirs(DATA_DIR, exist_ok=True)
DB_PATH = os.path.join(DATA_DIR, "system.db")
PROJECTS_DIR = os.path.join(DATA_DIR, "instances")
os.makedirs(PROJECTS_DIR, exist_ok=True)

bot = telebot.TeleBot(API_TOKEN)

# --- LIVE LOGGING GLOBALS ---
# Format: {user_id: {'project_id': 123, 'file_pointer': 0}}
live_log_subscribers = {}

# ---------------- DATABASE ----------------
conn = sqlite3.connect(DB_PATH, check_same_thread=False)
cursor = conn.cursor()

# Schema
cursor.execute('''CREATE TABLE IF NOT EXISTS users 
                  (user_id INTEGER PRIMARY KEY, full_name TEXT, expiry_date TEXT, status TEXT DEFAULT 'active')''')
cursor.execute('''CREATE TABLE IF NOT EXISTS owners (user_id INTEGER PRIMARY KEY, added_by TEXT)''')
cursor.execute('''CREATE TABLE IF NOT EXISTS access_keys (access_key TEXT PRIMARY KEY, expiry_date TEXT)''')
cursor.execute('''CREATE TABLE IF NOT EXISTS projects 
                  (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, display_name TEXT, sys_name TEXT, pid INTEGER, status TEXT)''')
conn.commit()

# ---------------- UTILS ----------------
def make_safe_name(name):
    clean = re.sub(r'[^a-zA-Z0-9]', '_', name.strip())
    return re.sub(r'_+', '_', clean).lower()

def is_king(user_id):
    return user_id == SUPER_OWNER_ID

def is_owner(user_id):
    if is_king(user_id): return True
    cursor.execute("SELECT user_id FROM owners WHERE user_id=?", (user_id,))
    return cursor.fetchone() is not None

def check_access(user_id):
    if is_owner(user_id): return True
    cursor.execute("SELECT expiry_date, status FROM users WHERE user_id=?", (user_id,))
    res = cursor.fetchone()
    if not res: return False
    if res[1] == 'blocked': return False
    
    try:
        expiry = datetime.strptime(res[0], "%Y-%m-%d %H:%M:%S")
        return datetime.now() < expiry
    except: return False

def is_process_alive(pid):
    if pid is None: return False
    try:
        p = psutil.Process(pid)
        return p.status() != psutil.STATUS_ZOMBIE
    except: return False

def cancel_markup():
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True)
    markup.add("❌ Cancel")
    return markup

# ---------------- BACKGROUND THREAD: LIVE LOGS ----------------
def monitor_logs():
    while True:
        try:
            # Iterate over a copy to allow modification during iteration
            for uid, data in list(live_log_subscribers.items()):
                try:
                    pid_db = data['project_id']
                    cursor.execute("SELECT user_id, sys_name FROM projects WHERE id=?", (pid_db,))
                    proj = cursor.fetchone()
                    
                    if not proj:
                        del live_log_subscribers[uid]
                        continue
                        
                    log_path = os.path.join(PROJECTS_DIR, str(proj[0]), proj[1], "log.txt")
                    
                    if os.path.exists(log_path):
                        with open(log_path, "r", encoding="utf-8", errors="ignore") as f:
                            # Seek to last read position
                            f.seek(data['file_pointer'])
                            new_data = f.read()
                            
                            if new_data:
                                # Update pointer
                                live_log_subscribers[uid]['file_pointer'] = f.tell()
                                # Send chunk (limit length to avoid huge messages)
                                if len(new_data) > 4000: new_data = new_data[-4000:]
                                bot.send_message(uid, f"```\n{new_data}\n```", parse_mode="Markdown")
                except Exception as e:
                    print(f"Log Error: {e}")
                    
        except Exception: pass
        time.sleep(2) # Check every 2 seconds

# Start Thread
log_thread = threading.Thread(target=monitor_logs, daemon=True)
log_thread.start()

# ---------------- COMMANDS ----------------
@bot.message_handler(commands=['start'])
def system_start(m):
    uid = m.from_user.id
    
    # Cancel any previous states
    if uid in user_states: del user_states[uid]
    
    if not check_access(uid):
        return bot.send_message(uid, "🚫 **ACCESS DENIED.**\nAuthorization Token Required.", parse_mode="Markdown")
    
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    markup.add("🚀 Deploy Instance", "📂 Manage Instances")
    if is_owner(uid): markup.add("🛡️ Admin Panel")
    
    header = "🖥️ **SYSTEM ONLINE**\n"
    info = f"👤 User: `{m.from_user.first_name}`\n🆔 ID: `{uid}`\n💎 Python Core: `v3.11`"
    
    bot.send_message(uid, f"{header}{info}\n\nSelect an operation from the console below.", parse_mode="Markdown", reply_markup=markup)

@bot.message_handler(commands=['redeem'])
def redeem_access(m):
    try:
        key = m.text.split()[1]
        cursor.execute("SELECT expiry_date FROM access_keys WHERE access_key=?", (key,))
        res = cursor.fetchone()
        if res:
            cursor.execute("INSERT OR REPLACE INTO users (user_id, full_name, expiry_date) VALUES (?, ?, ?)", 
                           (m.from_user.id, m.from_user.first_name, res[0]))
            cursor.execute("DELETE FROM access_keys WHERE access_key=?", (key,))
            conn.commit()
            bot.reply_to(m, f"✅ **Access Granted.**\nValid until: `{res[0]}`", parse_mode="Markdown")
        else:
            bot.reply_to(m, "❌ **Invalid or Expired Key.**")
    except:
        bot.reply_to(m, "⚠️ Usage: `/redeem [KEY]`")

# ---------------- GLOBAL CANCEL ----------------
@bot.message_handler(func=lambda m: m.text == "❌ Cancel")
def global_cancel(m):
    uid = m.from_user.id
    if uid in user_states: del user_states[uid]
    bot.send_message(uid, "🛑 **Operation Aborted.**", reply_markup=types.ReplyKeyboardRemove())
    system_start(m)

# ---------------- DEPLOYMENT ----------------
user_states = {}

@bot.message_handler(func=lambda m: m.text == "🚀 Deploy Instance")
def deploy_init(m):
    if not check_access(m.from_user.id): return
    user_states[m.from_user.id] = {'state': 'deploy_name'}
    bot.send_message(m.chat.id, "⌨️ **Initialize Deployment**\n\nEnter a unique name for this project:", parse_mode="Markdown", reply_markup=cancel_markup())

@bot.message_handler(func=lambda m: user_states.get(m.from_user.id, {}).get('state') == 'deploy_name')
def deploy_name_set(m):
    if m.text == "❌ Cancel": return
    
    uid = m.from_user.id
    name = m.text.strip()
    sys_name = make_safe_name(name)
    
    cursor.execute("SELECT id FROM projects WHERE user_id=? AND sys_name=?", (uid, sys_name))
    if cursor.fetchone():
        return bot.send_message(uid, "⚠️ **Conflict Detected.**\nA project with this name already exists. Try another.")
    
    path = os.path.join(PROJECTS_DIR, str(uid), sys_name)
    os.makedirs(path, exist_ok=True)
    
    user_states[uid] = {'state': 'deploy_upload', 'path': path, 'd_name': name, 's_name': sys_name}
    
    mk = types.ReplyKeyboardMarkup(resize_keyboard=True)
    mk.add("✅ Launch", "❌ Cancel")
    
    bot.send_message(uid, f"📂 **Directory Created:** `{name}`\n\n⬇️ **Upload Protocol:**\nSend your Python files (`main.py` is mandatory).\nPress **Launch** when finished.", parse_mode="Markdown", reply_markup=mk)

@bot.message_handler(content_types=['document'], func=lambda m: user_states.get(m.from_user.id, {}).get('state') in ['deploy_upload', 'update_upload'])
def handle_files(m):
    uid = m.from_user.id
    try:
        f_info = bot.get_file(m.document.file_id)
        downloaded = bot.download_file(f_info.file_path)
        path = os.path.join(user_states[uid]['path'], m.document.file_name)
        with open(path, 'wb') as f: f.write(downloaded)
        bot.reply_to(m, f"✅ `{m.document.file_name}` uploaded.", parse_mode="Markdown")
    except Exception as e:
        bot.reply_to(m, f"❌ Error: {e}")

@bot.message_handler(func=lambda m: m.text == "✅ Launch" and user_states.get(m.from_user.id, {}).get('state') == 'deploy_upload')
def execute_launch(m):
    uid = m.from_user.id
    data = user_states[uid]
    path = data['path']
    
    bot.send_message(uid, "⚙️ **Compiling & Starting Environment...**", reply_markup=types.ReplyKeyboardRemove())
    
    log_file_path = os.path.join(path, "log.txt")
    log_file = open(log_file_path, "w")
    
    try:
        # Install Requirements
        req_path = os.path.join(path, "requirements.txt")
        if os.path.exists(req_path):
            subprocess.run(["pip", "install", "-r", req_path], check=False, stdout=log_file, stderr=log_file)

        # Start Process
        proc = subprocess.Popen(["python", "main.py"], cwd=path, stdout=log_file, stderr=log_file)
        
        cursor.execute("INSERT INTO projects (user_id, display_name, sys_name, pid, status) VALUES (?, ?, ?, ?, ?)",
                       (uid, data['d_name'], data['s_name'], proc.pid, "running"))
        conn.commit()
        
        bot.send_message(uid, f"🚀 **Deployment Successful.**\n\n📌 Name: `{data['d_name']}`\n🔧 PID: `{proc.pid}`\n🟢 Status: Online", parse_mode="Markdown")
        del user_states[uid]
        system_start(m)
        
    except Exception as e:
        bot.send_message(uid, f"❌ **Critical Failure:** {str(e)}")
        del user_states[uid]

# ---------------- MANAGEMENT ----------------
@bot.message_handler(func=lambda m: m.text == "📂 Manage Instances")
def manage_list(m):
    uid = m.from_user.id
    cursor.execute("SELECT id, display_name, pid FROM projects WHERE user_id=?", (uid,))
    projs = cursor.fetchall()
    
    if not projs: return bot.send_message(uid, "📭 **No Instances Found.**")
    
    mk = types.InlineKeyboardMarkup()
    for p in projs:
        status = "🟢" if is_process_alive(p[2]) else "🔴"
        mk.add(types.InlineKeyboardButton(f"{status} {p[1]}", callback_data=f"mng_{p[0]}"))
    
    bot.send_message(uid, "🎛️ **Instance Control:** Select an instance.", reply_markup=mk)

@bot.callback_query_handler(func=lambda c: c.data.startswith('mng_'))
def instance_dashboard(c):
    pid_db = c.data.split('_')[1]
    cursor.execute("SELECT display_name, pid, user_id FROM projects WHERE id=?", (pid_db,))
    res = cursor.fetchone()
    if not res: return bot.answer_callback_query(c.id, "Instance not found.")
    
    is_live = is_process_alive(res[1])
    
    mk = types.InlineKeyboardMarkup(row_width=2)
    # Start/Stop
    btn_state = types.InlineKeyboardButton("🛑 Terminate" if is_live else "⚡ Initialize", callback_data=f"pw_{pid_db}")
    mk.add(btn_state)
    
    # Live Logs Logic
    is_watching = c.from_user.id in live_log_subscribers and live_log_subscribers[c.from_user.id]['project_id'] == int(pid_db)
    log_btn_text = "📡 Disable Live Logs" if is_watching else "📡 Enable Live Logs"
    log_callback = "livloff" if is_watching else f"livlon_{pid_db}"
    
    mk.add(types.InlineKeyboardButton(log_btn_text, callback_data=log_callback))
    mk.add(types.InlineKeyboardButton("📥 Fetch Log File", callback_data=f"getlog_{pid_db}"))
    mk.add(types.InlineKeyboardButton("♻️ Update Patch", callback_data=f"upd_{pid_db}"),
           types.InlineKeyboardButton("🗑️ Delete", callback_data=f"del_{pid_db}"))
    mk.add(types.InlineKeyboardButton("🔙 Return", callback_data="back_home"))

    status_txt = "Online 🟢" if is_live else "Offline 🔴"
    text = f"🎛️ **Instance Dashboard**\n\n📌 Target: `{res[0]}`\n📊 Status: {status_txt}"
    
    try:
        bot.edit_message_text(text, c.message.chat.id, c.message.message_id, parse_mode="Markdown", reply_markup=mk)
    except: pass

# ---------------- ADMIN PANEL ----------------
@bot.message_handler(func=lambda m: m.text == "🛡️ Admin Panel")
def admin_dash(m):
    if not is_owner(m.from_user.id): return
    
    mk = types.InlineKeyboardMarkup(row_width=1)
    mk.add(types.InlineKeyboardButton("🔑 Generate Access Key", callback_data="adm_gen_key"),
           types.InlineKeyboardButton("👥 Manage Users", callback_data="adm_users"),
           types.InlineKeyboardButton("🌐 Global Instance Monitor", callback_data="adm_all_projs"))
    
    if is_king(m.from_user.id):
        mk.add(types.InlineKeyboardButton("👑 Manage Owners", callback_data="adm_owners"))
        
    bot.send_message(m.chat.id, "🛡️ **Administrator Console**\nSelect a module:", reply_markup=mk)

# --- Key Generation ---
@bot.callback_query_handler(func=lambda c: c.data == "adm_gen_key")
def adm_key_init(c):
    msg = bot.send_message(c.message.chat.id, "🔑 **Access Generation**\n\nEnter the validity duration.\n\nFormats accepted:\n1. Days (e.g., `60`)\n2. Date (e.g., `2026-12-30`)", parse_mode="Markdown")
    bot.register_next_step_handler(msg, adm_key_process)

def adm_key_process(m):
    if m.text == "❌ Cancel": return system_start(m)
    try:
        inp = m.text.strip()
        final_date = None
        
        # Try Integer (Days)
        if inp.isdigit():
            final_date = datetime.now() + timedelta(days=int(inp))
        else:
            # Try Date Parse
            final_date = parser.parse(inp)
            
        formatted_date = final_date.strftime("%Y-%m-%d %H:%M:%S")
        
        # Generate Random Key
        import uuid
        key = str(uuid.uuid4())[:8].upper()
        
        cursor.execute("INSERT INTO access_keys VALUES (?, ?)", (key, formatted_date))
        conn.commit()
        
        bot.send_message(m.chat.id, f"✅ **Key Generated Successfully**\n\n🔑 Key: `{key}`\n📅 Expires: `{formatted_date}`", parse_mode="Markdown")
    except Exception as e:
        bot.send_message(m.chat.id, f"❌ **Format Error:** Could not interpret date. Try again.")

# --- Manage Users ---
@bot.callback_query_handler(func=lambda c: c.data == "adm_users")
def adm_list_users(c):
    cursor.execute("SELECT user_id, full_name, expiry_date, status FROM users")
    users = cursor.fetchall()
    mk = types.InlineKeyboardMarkup()
    for u in users:
        icon = "🔴" if u[3] == 'blocked' else "🟢"
        mk.add(types.InlineKeyboardButton(f"{icon} {u[1]}", callback_data=f"uact_{u[0]}"))
    bot.send_message(c.message.chat.id, "👥 **User Database**", reply_markup=mk)

@bot.callback_query_handler(func=lambda c: c.data.startswith('uact_'))
def adm_user_action(c):
    t_id = c.data.split('_')[1]
    cursor.execute("SELECT * FROM users WHERE user_id=?", (t_id,))
    u = cursor.fetchone()
    
    mk = types.InlineKeyboardMarkup(row_width=2)
    mk.add(types.InlineKeyboardButton("🚫 Block", callback_data=f"ublk_{t_id}"),
           types.InlineKeyboardButton("✅ Unblock", callback_data=f"uunb_{t_id}"))
    mk.add(types.InlineKeyboardButton("🗑️ Delete Database", callback_data=f"udel_{t_id}"))
    
    info = f"👤 **User Profile**\n\nID: `{u[0]}`\nName: `{u[1]}`\nExpires: `{u[2]}`\nStatus: `{u[3]}`"
    bot.send_message(c.message.chat.id, info, parse_mode="Markdown", reply_markup=mk)

# --- Global Projects ---
@bot.callback_query_handler(func=lambda c: c.data == "adm_all_projs")
def adm_all_projs(c):
    uid = c.from_user.id
    query = "SELECT id, display_name, user_id, pid FROM projects"
    
    # Logic: Sub-owners cannot see King's projects
    if not is_king(uid):
        query += f" WHERE user_id != {SUPER_OWNER_ID}"
        
    cursor.execute(query)
    projs = cursor.fetchall()
    
    mk = types.InlineKeyboardMarkup()
    for p in projs:
        status = "🟢" if is_process_alive(p[3]) else "🔴"
        mk.add(types.InlineKeyboardButton(f"{status} {p[1]} (ID: {p[2]})", callback_data=f"mng_{p[0]}"))
    
    bot.send_message(uid, "🌐 **Global Instance Monitor**", reply_markup=mk)

# --- Manage Owners (King Only) ---
@bot.callback_query_handler(func=lambda c: c.data == "adm_owners")
def adm_owners_list(c):
    if not is_king(c.from_user.id): return
    
    cursor.execute("SELECT user_id FROM owners")
    owners = cursor.fetchall()
    
    mk = types.InlineKeyboardMarkup()
    mk.add(types.InlineKeyboardButton("➕ Add New Owner", callback_data="adm_add_own"))
    for o in owners:
        mk.add(types.InlineKeyboardButton(f"👮 ID: {o[0]}", callback_data=f"odel_{o[0]}"))
    
    bot.send_message(c.message.chat.id, "👑 **Privileged Personnel**", reply_markup=mk)

@bot.callback_query_handler(func=lambda c: c.data == "adm_add_own")
def adm_add_owner_step(c):
    msg = bot.send_message(c.message.chat.id, "👮 **Elevate User**\nEnter the Numeric Telegram ID:")
    bot.register_next_step_handler(msg, lambda m: adm_save_owner(m))

def adm_save_owner(m):
    try:
        oid = int(m.text)
        cursor.execute("INSERT INTO owners VALUES (?, ?)", (oid, 'admin'))
        conn.commit()
        bot.send_message(m.chat.id, f"✅ **User {oid} elevated to Admin.**")
    except: bot.send_message(m.chat.id, "❌ Invalid ID.")

# ---------------- GENERIC CALLBACKS (Actions) ----------------
@bot.callback_query_handler(func=lambda c: True)
def action_handler(c):
    uid = c.from_user.id
    
    # Back Handler
    if c.data == "back_home":
        bot.delete_message(c.message.chat.id, c.message.message_id)
        # We can't trigger /start easily via callback, just send menu
        return

    # Parse Action
    if "_" not in c.data: return
    act, param = c.data.split('_', 1)

    # Database Actions
    if act == "ublk":
        cursor.execute("UPDATE users SET status='blocked' WHERE user_id=?", (param,))
        conn.commit()
        bot.answer_callback_query(c.id, "User Blocked.")
    
    elif act == "uunb":
        cursor.execute("UPDATE users SET status='active' WHERE user_id=?", (param,))
        conn.commit()
        bot.answer_callback_query(c.id, "User Unblocked.")
        
    elif act == "udel":
        cursor.execute("DELETE FROM users WHERE user_id=?", (param,))
        conn.commit()
        bot.answer_callback_query(c.id, "User Deleted.")

    # Project Actions
    elif act in ["pw", "del", "getlog", "upd", "livlon", "livloff"]:
        # Fetch Project Data
        cursor.execute("SELECT user_id, sys_name, pid, display_name FROM projects WHERE id=?", (param,))
        proj = cursor.fetchone()
        if not proj: return
        
        owner_id, s_name, pid, d_name = proj
        
        # Security Check
        if owner_id != uid and not is_owner(uid):
            return bot.answer_callback_query(c.id, "⛔ Authorization Failed.")

        path = os.path.join(PROJECTS_DIR, str(owner_id), s_name)
        log_path = os.path.join(path, "log.txt")

        if act == "pw":
            if is_process_alive(pid):
                try: psutil.Process(pid).terminate()
                except: pass
                cursor.execute("UPDATE projects SET pid=NULL WHERE id=?", (param,))
                conn.commit()
                bot.answer_callback_query(c.id, "Process Terminated.")
            else:
                log_file = open(log_path, "a")
                proc = subprocess.Popen(["python", "main.py"], cwd=path, stdout=log_file, stderr=log_file)
                cursor.execute("UPDATE projects SET pid=? WHERE id=?", (proc.pid, param))
                conn.commit()
                bot.answer_callback_query(c.id, "Process Initialized.")
            instance_dashboard(c) # Refresh UI
        
        elif act == "getlog":
            if os.path.exists(log_path):
                bot.send_document(c.message.chat.id, open(log_path, 'rb'), caption=f"📜 Log: {d_name}")
            else:
                bot.answer_callback_query(c.id, "Log file unavailable.")

        elif act == "del":
            if is_process_alive(pid):
                try: psutil.Process(pid).kill()
                except: pass
            shutil.rmtree(path, ignore_errors=True)
            cursor.execute("DELETE FROM projects WHERE id=?", (param,))
            conn.commit()
            bot.delete_message(c.message.chat.id, c.message.message_id)
            bot.send_message(c.message.chat.id, f"🗑️ **Deleted:** `{d_name}`", parse_mode="Markdown")

        elif act == "livlon":
            # Start Watching
            file_ptr = 0
            if os.path.exists(log_path): file_ptr = os.path.getsize(log_path)
            live_log_subscribers[uid] = {'project_id': int(param), 'file_pointer': file_ptr}
            bot.answer_callback_query(c.id, "Live Logs: ACTIVE")
            instance_dashboard(c)

        elif act == "livloff":
            if uid in live_log_subscribers: del live_log_subscribers[uid]
            bot.answer_callback_query(c.id, "Live Logs: DISABLED")
            instance_dashboard(c)

        elif act == "upd":
            # Start Update Flow
            bot.delete_message(c.message.chat.id, c.message.message_id)
            user_states[uid] = {'state': 'update_upload', 'path': path, 'pid_db': param, 'd_name': d_name}
            mk = types.ReplyKeyboardMarkup(resize_keyboard=True).add("✅ Patch System", "❌ Cancel")
            bot.send_message(c.message.chat.id, f"♻️ **Update Sequence:** `{d_name}`\nUpload new files, then press **Patch System**.", parse_mode="Markdown", reply_markup=mk)

# Update Finisher
@bot.message_handler(func=lambda m: m.text == "✅ Patch System")
def patch_finish(m):
    uid = m.from_user.id
    if 'pid_db' not in user_states.get(uid, {}): return
    
    data = user_states[uid]
    pid_db = data['pid_db']
    path = data['path']
    
    # Restart Sequence
    cursor.execute("SELECT pid FROM projects WHERE id=?", (pid_db,))
    old_pid = cursor.fetchone()[0]
    
    if is_process_alive(old_pid):
        try: psutil.Process(old_pid).kill()
        except: pass
        
    # Start New
    log_file = open(os.path.join(path, "log.txt"), "a")
    proc = subprocess.Popen(["python", "main.py"], cwd=path, stdout=log_file, stderr=log_file)
    
    cursor.execute("UPDATE projects SET pid=? WHERE id=?", (proc.pid, pid_db))
    conn.commit()
    
    bot.send_message(uid, f"✅ **Patch Applied & System Restarted.**\nPID: `{proc.pid}`", parse_mode="Markdown")
    del user_states[uid]
    system_start(m)

# ---------------- BOOT ----------------
print(">> SYSTEM ONLINE")
bot.infinity_polling()
