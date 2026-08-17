import logging
import re
import imaplib
import email
from email.header import decode_header
import sqlite3
import random
import asyncio
import os
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
from datetime import datetime, timedelta

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ApplicationBuilder, CommandHandler, CallbackQueryHandler, 
    MessageHandler, filters, ContextTypes, ConversationHandler
)

# === Telegram Bot Token ===
BOT_TOKEN = "8831479869:AAF-YcH6wqCsSBOQzmxXeQrWzYmU9mvi7_s"

logging.basicConfig(format='%(asctime)s - %(name)s - %(levelname)s - %(message)s', level=logging.INFO)
WAITING_EMAIL_INPUT = 1

# === RENDER PORT BINDING (HTTP KEEP-ALIVE SERVER) ===
class KeepAliveHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-type', 'text/html')
        self.end_headers()
        self.wfile.write(b"OTP Bot Service is Active and Running!")

    def log_message(self, format, *args):
        return

def run_http_server():
    port = int(os.environ.get("PORT", 8080))
    try:
        server = HTTPServer(('0.0.0.0', port), KeepAliveHandler)
        server.serve_forever()
    except Exception as e:
        print(f"HTTP Server Exception: {e}")

# === DATABASE FUNCTIONS ===
def init_db():
    conn = sqlite3.connect("otp_bot.db")
    cursor = conn.cursor()
    cursor.execute('''CREATE TABLE IF NOT EXISTS user_emails (user_id INTEGER, email TEXT, app_password TEXT, PRIMARY KEY (user_id, email))''')
    cursor.execute('''CREATE TABLE IF NOT EXISTS generated_history (user_id INTEGER, gen_email TEXT, created_at TIMESTAMP)''')
    conn.commit()
    conn.close()

init_db()

def get_all_user_emails():
    try:
        conn = sqlite3.connect("otp_bot.db")
        cursor = conn.cursor()
        cursor.execute("SELECT user_id, email, app_password FROM user_emails")
        rows = cursor.fetchall()
        conn.close()
        return rows
    except Exception:
        return []

def get_user_emails(user_id):
    conn = sqlite3.connect("otp_bot.db")
    cursor = conn.cursor()
    cursor.execute("SELECT email, app_password FROM user_emails WHERE user_id = ?", (user_id,))
    rows = cursor.fetchall()
    conn.close()
    return rows

def add_user_email(user_id, mail_addr, app_pass):
    conn = sqlite3.connect("otp_bot.db")
    cursor = conn.cursor()
    cursor.execute("INSERT OR REPLACE INTO user_emails VALUES (?, ?, ?)", (user_id, mail_addr, app_pass))
    conn.commit()
    conn.close()

def delete_user_email(user_id, mail_addr):
    conn = sqlite3.connect("otp_bot.db")
    cursor = conn.cursor()
    cursor.execute("DELETE FROM user_emails WHERE user_id = ? AND email = ?", (user_id, mail_addr))
    conn.commit()
    conn.close()

def extract_otp(text):
    patterns = [
        r'(?:code|otp|pin|verification)[\s:]*([0-9]{4,8})',
        r'\b[0-9]{4,8}\b'
    ]
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return match.group(1) if match.groups() else match.group(0)
    return None

# === FAST HEADER-ONLY FETCH & GMAIL DELETE ===
def fetch_and_delete_otps_sync(user_email, app_password):
    results = []
    mail = None
    try:
        mail = imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=7)
        mail.login(user_email, app_password.replace(" ", ""))
        mail.select("INBOX")
        
        status, messages = mail.search(None, 'UNSEEN')
        if status == 'OK' and messages[0]:
            for e_id in messages[0].split():
                # শুধুমাত্র Subject ও From হেডার পঠিত হবে
                _, msg_data = mail.fetch(e_id, '(BODY.PEEK[HEADER.FIELDS (SUBJECT FROM)])')
                for response_part in msg_data:
                    if isinstance(response_part, tuple):
                        msg = email.message_from_bytes(response_part[1])
                        
                        subject_header = msg.get("Subject", "")
                        subject = ""
                        if subject_header:
                            decoded_seq = decode_header(subject_header)
                            subject = "".join([
                                b.decode(enc or 'utf-8', errors='ignore') if isinstance(b, bytes) else b 
                                for b, enc in decoded_seq
                            ])
                        
                        from_ = msg.get("From", "Unknown")
                        otp = extract_otp(subject)
                        
                        results.append({
                            "from": str(from_),
                            "subject": str(subject),
                            "otp": otp
                        })
                        
                        # ওটিপি রিড করে জিমেইল থেকে ডিলিট
                        mail.store(e_id, '+FLAGS', '\\Deleted')
            
            mail.expunge()
    except Exception as e:
        print(f"IMAP Safety Catch for {user_email}: {e}")
    finally:
        if mail:
            try:
                mail.close()
            except Exception:
                pass
            try:
                mail.logout()
            except Exception:
                pass
    return results

def is_gen_email_used_recently(user_id, gen_email):
    conn = sqlite3.connect("otp_bot.db")
    cursor = conn.cursor()
    time_limit = datetime.now() - timedelta(hours=24)
    cursor.execute("SELECT 1 FROM generated_history WHERE user_id = ? AND gen_email = ? AND created_at > ?", (user_id, gen_email, time_limit))
    res = cursor.fetchone()
    conn.close()
    return res is not None

def save_generated_email(user_id, gen_email):
    conn = sqlite3.connect("otp_bot.db")
    cursor = conn.cursor()
    cursor.execute("INSERT INTO generated_history VALUES (?, ?, ?)", (user_id, gen_email, datetime.now()))
    conn.commit()
    conn.close()

def generate_capitalized_format(user_id, email_addr):
    if "@" not in email_addr:
        return None
    username, domain = email_addr.split("@", 1)
    for _ in range(50):
        cap_username = "".join(c.upper() if random.choice([True, False]) else c.lower() for c in username)
        formatted_email = f"{cap_username}@{domain}"
        if not is_gen_email_used_recently(user_id, formatted_email):
            save_generated_email(user_id, formatted_email)
            return formatted_email
    return None

def main_menu_keyboard():
    keyboard = [
        [InlineKeyboardButton("📧 My current email", callback_data="my_emails")],
        [InlineKeyboardButton("➕ Add another mail", callback_data="add_email")],
        [InlineKeyboardButton("🗑️ Remove mail", callback_data="remove_email")],
        [InlineKeyboardButton("🔤 Generate capitalization format", callback_data="gen_cap")]
    ]
    return InlineKeyboardMarkup(keyboard)

# === TELEGRAM AUTO-DELETE TASK (30 SECONDS) ===
async def delete_telegram_msg(bot, chat_id, message_id, delay=30):
    await asyncio.sleep(delay)
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
    except Exception:
        pass

# === BACKGROUND SAFE AUTO-CHECKER TASK ===
async def auto_otp_checker(app):
    while True:
        try:
            users_emails = await asyncio.to_thread(get_all_user_emails)
            for user_id, mail_addr, app_pass in users_emails:
                otps = await asyncio.to_thread(fetch_and_delete_otps_sync, mail_addr, app_pass)
                for item in otps:
                    response = f"⚡ *AUTO OTP RECEIVED!*\n\n"
                    response += f"📥 *To:* `{mail_addr}`\n"
                    response += f"👤 *From:* {item['from']}\n"
                    response += f"📌 *Subject:* {item['subject']}\n"
                    if item['otp']:
                        response += f"\n🔑 *OTP Code:* `{item['otp']}`"
                    
                    response += "\n\n⏱️ _(মেসেজটি ৩০ সেকেন্ড পর অটো ডিলিট হয়ে যাবে এবং জিমেইল থেকে মুছে ফেলা হয়েছে)_"
                    
                    sent_msg = await app.bot.send_message(chat_id=user_id, text=response, parse_mode="Markdown")
                    
                    # টেলিগ্রাম মেসেজ ৩০ সেকেন্ড পর স্বয়ংক্রিয়ভাবে মুছে যাবে
                    asyncio.create_task(delete_telegram_msg(app.bot, user_id, sent_msg.message_id, 30))
        except Exception as e:
            print(f"Background Loop Error: {e}")

        # জিমেইল ও Render ব্লক এড়াতে ১৫ সেকেন্ড লুপ ইন্টারভাল
        await asyncio.sleep(15)

# === TELEGRAM HANDLERS ===
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("👋 *Gmail Auto-OTP Reader Active!*", parse_mode="Markdown", reply_markup=main_menu_keyboard())

async def button_click(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id
    data = query.data

    if data == "my_emails":
        emails = get_user_emails(user_id)
        msg = "📧 *Your Currently Added Emails:*\n\n" + "\n".join([f"{i}. `{e[0]}`" for i, e in enumerate(emails, 1)]) if emails else "⚠️ No emails added."
        await query.edit_message_text(msg, parse_mode="Markdown", reply_markup=main_menu_keyboard())

    elif data == "gen_cap":
        emails = get_user_emails(user_id)
        if not emails:
            await query.edit_message_text("⚠️ Add an email first.", reply_markup=main_menu_keyboard())
            return
        gen_email = generate_capitalized_format(user_id, emails[0][0])
        msg = f"✨ *Generated Format (24h Unique):*\n\n`{gen_email}`" if gen_email else "⚠️ Limit reached."
        await query.edit_message_text(msg, parse_mode="Markdown", reply_markup=main_menu_keyboard())

    elif data == "remove_email":
        emails = get_user_emails(user_id)
        if not emails:
            await query.edit_message_text("⚠️ No email to remove.", reply_markup=main_menu_keyboard())
            return
        buttons = [[InlineKeyboardButton(f"❌ {e[0]}", callback_data=f"del_{e[0]}")] for e in emails]
        buttons.append([InlineKeyboardButton("🔙 Main Menu", callback_data="main_menu")])
        await query.edit_message_text("Select an email to remove:", reply_markup=InlineKeyboardMarkup(buttons))

    elif data.startswith("del_"):
        delete_user_email(user_id, data.replace("del_", ""))
        await query.edit_message_text("✅ Email removed successfully!", reply_markup=main_menu_keyboard())

    elif data == "main_menu":
        await query.edit_message_text("Main Menu:", reply_markup=main_menu_keyboard())

async def start_add_email(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    await query.edit_message_text("📝 Send Gmail & App Password:\n\n`your_email@gmail.com abcd1234efgh5678`", parse_mode="Markdown")
    return WAITING_EMAIL_INPUT

async def save_added_email(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.message.from_user.id
    parts = update.message.text.strip().split()
    if len(parts) != 2:
        await update.message.reply_text("❌ Format error!", parse_mode="Markdown")
        return WAITING_EMAIL_INPUT
    add_user_email(user_id, parts[0], parts[1])
    await update.message.reply_text(f"✅ Added: `{parts[0]}`", parse_mode="Markdown", reply_markup=main_menu_keyboard())
    return ConversationHandler.END

async def cancel_add(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Cancelled.", reply_markup=main_menu_keyboard())
    return ConversationHandler.END

async def post_init(app):
    asyncio.create_task(auto_otp_checker(app))

if __name__ == "__main__":
    # Render Web Service HTTP Port Server
    threading.Thread(target=run_http_server, daemon=True).start()

    app = ApplicationBuilder().token(BOT_TOKEN).post_init(post_init).build()
    
    conv_handler = ConversationHandler(
        entry_points=[CallbackQueryHandler(start_add_email, pattern="^add_email$")],
        states={WAITING_EMAIL_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, save_added_email)]},
        fallbacks=[CommandHandler("cancel", cancel_add)]
    )
    
    app.add_handler(CommandHandler("start", start))
    app.add_handler(conv_handler)
    app.add_handler(CallbackQueryHandler(button_click))
    
    app.run_polling(drop_pending_updates=True)