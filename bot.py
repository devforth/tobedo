import os
import re
from dotenv import load_dotenv
from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, ContextTypes, CallbackQueryHandler

# Load environment variables from .env file
load_dotenv()
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")

if not TOKEN:
    raise RuntimeError("TELEGRAM_BOT_TOKEN is missing from .env file!")

import sqlite3
from datetime import datetime

import os
DB_FILE = os.path.join(os.path.dirname(__file__), "grocery.db")
print("Using DB file:", os.path.abspath(DB_FILE))

# --- PRUNE FLAG ---
prune_next_command = set()  # chat_id set

def init_db():
    with sqlite3.connect(DB_FILE) as conn:
        conn.execute('''
            CREATE TABLE IF NOT EXISTS grocery_list (
                item_id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER,
                item_text TEXT NOT NULL,
                is_purchased INTEGER DEFAULT 0,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        ''')

init_db()

async def prune_if_needed(chat_id):
    if chat_id in prune_next_command:
        with sqlite3.connect(DB_FILE) as conn:
            conn.execute("DELETE FROM grocery_list WHERE chat_id = ? AND is_purchased = 1", (chat_id,))
            conn.commit()
        prune_next_command.discard(chat_id)

def parse_items(text: str):
    # Split on any whitespace or comma, including newlines
    items = re.split(r'[\s,]+', text.strip())
    return [item.strip() for item in items if item.strip()]

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await prune_if_needed(update.effective_chat.id)
    await update.message.reply_text("👋 Hello! I'm your Grocery List Bot. Use /help to see what I can do.")

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await prune_if_needed(update.effective_chat.id)
    await update.message.reply_text(
        "Commands available:\n"
        "/add <items> - Add grocery items\n"
        "/list - Show your grocery list\n"
        "/goShopping - Show grocery list as a checklist with toggles\n"
        "/whatsLeft - Show unpurchased items\n"
        "/done - Clear the list and announce who finished shopping\n"
        "/help - Show this help message"
    )

async def add_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await prune_if_needed(update.effective_chat.id)
    chat_id = update.effective_chat.id
    await prune_if_needed(chat_id)
    # Get all text after the command (removes '/add' from start, keeps newlines)
    items_text = update.message.text[len('/add'):].strip()
    items = parse_items(items_text)
    if not items:
        await update.message.reply_text("No valid items found. Example: /add milk, eggs")
        return
    with sqlite3.connect(DB_FILE) as conn:
        for item in items:
            # Only add if not already present and not purchased
            exists = conn.execute(
                "SELECT 1 FROM grocery_list WHERE item_text = ? AND is_purchased = 0",
                (item,)
            ).fetchone()
            if not exists:
                conn.execute(
                    "INSERT INTO grocery_list (item_text, is_purchased, created_at) VALUES (?, 0, ?)",
                    (item, datetime.utcnow().isoformat())
                )
        conn.commit()
    await update.message.reply_text(f"Added {len(items)} item(s): {', '.join(items)}")
    # Reset lock on /add
    locked_whatsleft.pop(chat_id, None)

async def list_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    # Purge checked items before showing the list
    with sqlite3.connect(DB_FILE) as conn:
        conn.execute("DELETE FROM grocery_list WHERE is_purchased = 1")
        conn.commit()
        rows = conn.execute(
            "SELECT item_text FROM grocery_list ORDER BY created_at ASC"
        ).fetchall()
    if not rows:
        await update.message.reply_text("Your grocery list is empty! Use /add to add items.")
        return
    response = "Grocery list:\n" + "\n".join(f"- {row[0]}" for row in rows)
    await update.message.reply_text(response)

from telegram import InlineKeyboardMarkup, InlineKeyboardButton

CHECK_CHAR = '✅'
UNCHECK_CHAR = '⬜'

def get_checklist_keyboard(chat_id):
    with sqlite3.connect(DB_FILE) as conn:
        rows = conn.execute(
            "SELECT item_id, item_text, is_purchased FROM grocery_list ORDER BY created_at ASC"
        ).fetchall()
    keyboard = []
    for row in rows:
        item_id, item_text, is_purchased = row
        checked = bool(is_purchased)
        btn_text = f"{CHECK_CHAR if checked else UNCHECK_CHAR} {item_text}"
        keyboard.append([InlineKeyboardButton(btn_text, callback_data=f"toggle__{item_id}")])
    return InlineKeyboardMarkup(keyboard)

async def go_shopping_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    # Purge checked items before showing the checklist
    with sqlite3.connect(DB_FILE) as conn:
        conn.execute("DELETE FROM grocery_list WHERE is_purchased = 1")
        conn.commit()
        rows = conn.execute(
            "SELECT item_id FROM grocery_list"
        ).fetchall()
    if not rows:
        await update.message.reply_text("Your grocery list is empty! Use /add to add items.")
        return
    reply_markup = get_checklist_keyboard(chat_id)
    await update.message.reply_text("🛒 Tap an item to toggle:", reply_markup=reply_markup)

async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await prune_if_needed(update.effective_chat.id)
    query = update.callback_query
    chat_id = query.message.chat_id
    data = query.data
    if data.startswith("toggle__"):
        item_id = int(data.split("__")[1])
        with sqlite3.connect(DB_FILE) as conn:
            row = conn.execute(
                "SELECT is_purchased FROM grocery_list WHERE item_id = ?",
                (item_id,)
            ).fetchone()
            if row is not None:
                new_state = 0 if row[0] else 1
                conn.execute(
                    "UPDATE grocery_list SET is_purchased = ? WHERE item_id = ?",
                    (new_state, item_id)
                )
                conn.commit()
        # Update checklist to show current toggled state
        reply_markup = get_checklist_keyboard(chat_id)
        await query.edit_message_reply_markup(reply_markup=reply_markup)
    await query.answer()

async def whats_left_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    # Purge checked items before showing what's left
    with sqlite3.connect(DB_FILE) as conn:
        conn.execute("DELETE FROM grocery_list WHERE is_purchased = 1")
        conn.commit()
        rows = conn.execute(
            "SELECT item_text FROM grocery_list ORDER BY created_at ASC"
        ).fetchall()
        items = [row[0] for row in rows]
    if not items:
        await update.message.reply_text("🎉 All items are checked off! Time to shop again?")
        return
    response = "Still to buy:\n" + "\n".join(f"- {item}" for item in items)
    await update.message.reply_text(response)

async def done_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await prune_if_needed(update.effective_chat.id)
    chat_id = update.effective_chat.id
    await prune_if_needed(chat_id)
    with sqlite3.connect(DB_FILE) as conn:
        conn.execute("DELETE FROM grocery_list")
        conn.commit()
    user = update.effective_user
    name = user.full_name if user else "Someone"
    await update.message.reply_text(f"🛒 {name} has finished shopping! The list has been cleared.")

from telegram.ext import MessageHandler, filters

async def debug_all(update: Update, context: ContextTypes.DEFAULT_TYPE):
    print("DEBUG UPDATE:", update)

if __name__ == "__main__":
    app = ApplicationBuilder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("add", add_command))
    app.add_handler(CommandHandler("list", list_command))
    app.add_handler(CommandHandler("goShopping", go_shopping_command))
    app.add_handler(CommandHandler("whatsLeft", whats_left_command))
    app.add_handler(CommandHandler("done", done_command))
    app.add_handler(CallbackQueryHandler(button_callback))
    app.add_handler(MessageHandler(filters.ALL, debug_all))
    print("Bot is running. Press Ctrl+C to stop.")
    app.run_polling()
