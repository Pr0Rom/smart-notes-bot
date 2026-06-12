"""
=============================================================
 Smart Notes Telegram Bot — Version 5.0
 New in v5:
   - Secrets loaded from .env (python-dotenv) — safe for GitHub
   - /search <query>  — full-text search across all user notes
   - 🗑️ Delete button  — removes a note permanently
   - All v4 features preserved (multi-user, AI summary, smart chunking)

 Install dependencies:
   pip install pyTelegramBotAPI google-genai python-dotenv
=============================================================
"""

import sys
import io
import json
import os
from datetime import datetime

# Load .env file BEFORE any os.getenv() calls
from dotenv import load_dotenv
load_dotenv()

import telebot
from telebot import types
import google.genai as genai

# Fix Windows terminal encoding so print() can output Unicode/emoji
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")


# =============================================================
# ⚙️  CONFIGURATION  — values come from .env, never hard-coded
# =============================================================

BOT_TOKEN  = os.getenv("BOT_TOKEN")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")

# Validate that secrets were actually loaded
if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN not found. Make sure .env exists and contains BOT_TOKEN=...")
if not GEMINI_API_KEY:
    raise RuntimeError("GEMINI_API_KEY not found. Make sure .env exists and contains GEMINI_API_KEY=...")

# Primary model — gemini-2.5-flash is the latest free model
GEMINI_MODEL          = "gemini-2.5-flash"
# Fallback model — used automatically if primary returns 404 / quota error
GEMINI_MODEL_FALLBACK = "gemini-2.0-flash"

# Path to the JSON file that stores ALL users' notes
NOTES_FILE = "notes.json"

# Telegram's hard character limit per message; 4000 gives a safe buffer
TELEGRAM_MAX_CHARS = 4000


# =============================================================
# 🤖  CLIENT INITIALIZATION
# =============================================================

bot    = telebot.TeleBot(BOT_TOKEN)
client = genai.Client(api_key=GEMINI_API_KEY)


# =============================================================
# 🗄️  STORAGE LAYER — multi-user JSON
#
# Schema:
# {
#   "<user_id>": [
#     {
#       "title":         str,   # first 5 words
#       "date":          str,   # "YYYY-MM-DD HH:MM:SS"
#       "original_text": str,   # complete, unmodified text
#       "ai_summary":    str    # Gemini-generated summary
#     },
#     ...
#   ]
# }
# =============================================================

def _load_all() -> dict:
    """Loads the full notes.json. Returns {} if file doesn't exist."""
    if os.path.exists(NOTES_FILE):
        with open(NOTES_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def _save_all(data: dict) -> None:
    """Writes the full data dict back to notes.json."""
    with open(NOTES_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def migrate_if_needed() -> None:
    """
    One-time migration: if notes.json is an old flat LIST,
    moves all entries under the key 'legacy_import' without losing data.
    """
    if not os.path.exists(NOTES_FILE):
        return

    with open(NOTES_FILE, "r", encoding="utf-8") as f:
        raw = json.load(f)

    if isinstance(raw, list):
        print("[MIGRATION] Old flat-list format detected — converting...")
        migrated = []
        for note in raw:
            migrated.append({
                "title":         note.get("title", ""),
                "date":          note.get("created_at") or note.get("date", ""),
                "original_text": note.get("full_text")  or note.get("original_text", ""),
                "ai_summary":    note.get("ai_summary", ""),
            })
        _save_all({"legacy_import": migrated} if migrated else {})
        print(f"[MIGRATION] Done. {len(raw)} note(s) moved to 'legacy_import'.")
    else:
        print("[MIGRATION] notes.json already in multi-user format — no migration needed.")


def get_user_notes(user_id: int) -> list:
    """Returns the list of notes for a specific user ([] if none)."""
    return _load_all().get(str(user_id), [])


def save_user_notes(user_id: int, notes: list) -> None:
    """Saves (overwrites) notes for one user; all other users untouched."""
    data = _load_all()
    data[str(user_id)] = notes
    _save_all(data)


# =============================================================
# 🤖  AI SUMMARY — Google Gemini with automatic fallback
# =============================================================

AI_PROMPT = """\
Ти — експерт із структурування інформації. Твоє завдання — прибрати всю воду \
з наданого тексту та зробити швидку вижимку **українською мовою**.

Формат відповіді (строго дотримуйся, без зайвих слів):
💡 ГОЛОВНА СУТЬ: (1-2 речення)
📌 КЛЮЧОВІ ТЕЗИ:
• ...
• ...
• ...
🏷️ ТЕГИ: #тег1 #тег2 #тег3

Текст для аналізу:
---
{text}
---
"""


def get_ai_summary(text: str) -> str:
    """
    Sends text to Gemini and returns a structured Ukrainian summary.

    Strategy:
      1. Try GEMINI_MODEL (gemini-2.5-flash).
      2. On any error, retry with GEMINI_MODEL_FALLBACK (gemini-2.0-flash).
      3. If both fail — return a human-readable notice (bot keeps running).
    """
    prompt = AI_PROMPT.format(text=text)

    # --- Attempt 1: primary model ---
    try:
        response = client.models.generate_content(
            model=GEMINI_MODEL, contents=prompt
        )
        print(f"[AI] Summary generated with {GEMINI_MODEL}")
        return response.text.strip()
    except Exception as primary_err:
        print(f"[AI WARN] {GEMINI_MODEL} failed: {primary_err}")
        print(f"[AI] Retrying with fallback: {GEMINI_MODEL_FALLBACK}...")

    # --- Attempt 2: fallback model ---
    try:
        response = client.models.generate_content(
            model=GEMINI_MODEL_FALLBACK, contents=prompt
        )
        print(f"[AI] Summary generated with fallback {GEMINI_MODEL_FALLBACK}")
        return response.text.strip()
    except Exception as fallback_err:
        print(f"[AI ERROR] Fallback also failed: {fallback_err}")
        return (
            f"⚠️ AI-вижимка тимчасово недоступна.\n"
            f"Спробував моделі: {GEMINI_MODEL} та {GEMINI_MODEL_FALLBACK}.\n"
            f"Помилка: {fallback_err}\n\n"
            f"Оригінальний текст збережено — натисни\n"
            f"'📋 Показати повний текст', щоб прочитати його."
        )


# =============================================================
# ✂️  SMART CHUNKING
# =============================================================

def build_chunks(text: str) -> list:
    """
    Splits a long string into a list of strings ≤ TELEGRAM_MAX_CHARS.

    Priority:
      1. Split on paragraph breaks (\\n\\n) — preserves semantic blocks.
      2. Fall back to single newlines (\\n).
      3. Hard-split any line that is still too long (last resort).

    No characters are ever lost.
    """
    paragraphs = text.split('\n\n')
    chunks, current = [], ""

    for para in paragraphs:
        candidate = (current + '\n\n' + para) if current else para
        if len(candidate) <= TELEGRAM_MAX_CHARS:
            current = candidate
        else:
            if current:
                chunks.append(current)
            current = ""
            for line in para.split('\n'):
                candidate = (current + '\n' + line) if current else line
                if len(candidate) <= TELEGRAM_MAX_CHARS:
                    current = candidate
                else:
                    if current:
                        chunks.append(current)
                    current = ""
                    while len(line) > TELEGRAM_MAX_CHARS:
                        chunks.append(line[:TELEGRAM_MAX_CHARS])
                        line = line[TELEGRAM_MAX_CHARS:]
                    current = line

    if current.strip():
        chunks.append(current)
    return chunks


def smart_send(bot_instance, chat_id: int, text: str,
               reply_markup=None) -> None:
    """
    Sends text, splitting into 'Частина X/Y' chunks if needed.
    reply_markup is attached only to the LAST chunk.
    """
    chunks = build_chunks(text)
    total  = len(chunks)
    for i, chunk in enumerate(chunks, start=1):
        label  = f"[ Частина {i}/{total} ]\n\n" if total > 1 else ""
        markup = reply_markup if i == total else None
        bot_instance.send_message(chat_id, label + chunk, reply_markup=markup)


# =============================================================
# 🏗️  INLINE KEYBOARD BUILDERS
# =============================================================

def build_notes_keyboard(notes: list, callback_prefix: str = "note") -> types.InlineKeyboardMarkup:
    """
    Builds an InlineKeyboardMarkup with one button per note.

    Args:
        notes           : list of note dicts to display
        callback_prefix : prefix for callback_data ("note" for /list,
                          "snote" for /search results)
    Returns:
        InlineKeyboardMarkup
    """
    keyboard = types.InlineKeyboardMarkup(row_width=1)
    for idx, note in enumerate(notes, start=1):
        title_preview = note.get("title", "")[:30]
        if len(note.get("title", "")) > 30:
            title_preview += "..."
        date_short = note.get("date", "")[:10]
        btn = types.InlineKeyboardButton(
            text=f"#{idx}  {date_short}  {title_preview}",
            # callback_data: "<prefix>_<0-based-index>"
            callback_data=f"{callback_prefix}_{idx - 1}"
        )
        keyboard.add(btn)
    return keyboard


# =============================================================
# 🛠️  NOTE CREATION
# =============================================================

def create_and_save_note(user_id: int, text: str) -> tuple:
    """
    Builds a note, calls Gemini for a summary, appends to user's list.
    Returns (note dict, total count for this user).
    """
    words = text.split()
    note  = {
        "title":         " ".join(words[:5]),
        "date":          datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "original_text": text,
        "ai_summary":    get_ai_summary(text),
    }
    notes = get_user_notes(user_id)
    notes.append(note)
    save_user_notes(user_id, notes)
    return note, len(notes)


# =============================================================
# 📌  COMMAND HANDLERS
# =============================================================

@bot.message_handler(commands=["start"])
def handle_start(message):
    bot.send_message(
        message.chat.id,
        "Привіт! Я — Smart Notes Bot v5.0\n\n"
        "Надішли будь-який текст — збережу і зроблю AI-вижимку.\n"
        "Кожен користувач бачить тільки свої нотатки.\n\n"
        "/list              — переглянути свої нотатки\n"
        "/search <запит>    — пошук серед нотаток\n"
        "/help              — детальна довідка"
    )


@bot.message_handler(commands=["help"])
def handle_help(message):
    bot.send_message(
        message.chat.id,
        "Як користуватись:\n\n"
        "Надішли будь-який текст → бот збереже і зробить AI-вижимку.\n\n"
        "/list — список нотаток (кнопки)\n"
        "  → натисни кнопку → AI-вижимка\n"
        "  → 'Показати повний текст' → оригінал\n"
        "  → 'Видалити нотатку' → видалення\n\n"
        "/search <слово> — пошук за словом у заголовку,\n"
        "  тексті та тегах нотаток.\n\n"
        "Твої нотатки бачиш тільки ти."
    )


@bot.message_handler(commands=["list"])
def handle_list(message):
    """Shows a compact InlineKeyboard index of the user's notes."""
    user_id = message.from_user.id
    notes   = get_user_notes(user_id)

    if not notes:
        bot.send_message(
            message.chat.id,
            "У тебе поки що немає збережених нотаток.\n"
            "Просто напиши мені щось, щоб зберегти першу!"
        )
        return

    try:
        bot.send_message(
            message.chat.id,
            f"Твої нотатки ({len(notes)} шт.)\n"
            "Натисни на нотатку, щоб побачити AI-вижимку:",
            reply_markup=build_notes_keyboard(notes, callback_prefix="note")
        )
    except Exception as e:
        print(f"[ERROR] /list user={user_id}: {e}")
        bot.send_message(message.chat.id, f"Помилка при завантаженні нотаток:\n{e}")


@bot.message_handler(commands=["search"])
def handle_search(message):
    """
    /search <query>
    Searches the requesting user's notes for <query> in:
      - title
      - original_text
      - ai_summary  (catches tag matches too, e.g. #промпт)
    Returns an InlineKeyboard of matching notes, or a 'not found' notice.
    """
    user_id = message.from_user.id

    # Extract the query (everything after "/search ")
    parts = message.text.strip().split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        bot.send_message(
            message.chat.id,
            "Вкажи пошуковий запит після команди.\n"
            "Приклад: /search промпт"
        )
        return

    query = parts[1].strip().lower()
    notes = get_user_notes(user_id)

    # Search across title, original_text and ai_summary (case-insensitive)
    matches = []
    for note in notes:
        haystack = " ".join([
            note.get("title", ""),
            note.get("original_text", ""),
            note.get("ai_summary", ""),
        ]).lower()
        if query in haystack:
            matches.append(note)

    if not matches:
        bot.send_message(
            message.chat.id,
            f"Нічого не знайдено за запитом: «{query}»"
        )
        return

    try:
        # Use "snote" prefix so the callback handler knows these come from search
        bot.send_message(
            message.chat.id,
            f"Знайдено нотаток за запитом «{query}»: {len(matches)} шт.\n"
            "Натисни, щоб відкрити:",
            reply_markup=build_notes_keyboard(matches, callback_prefix="snote")
        )
        # Store the search results temporarily in memory so the callback
        # can retrieve the correct note. We key by user_id.
        _search_cache[user_id] = matches
    except Exception as e:
        print(f"[ERROR] /search user={user_id}: {e}")
        bot.send_message(message.chat.id, f"Помилка при пошуку:\n{e}")


# In-memory cache for search results (maps user_id → list of matched notes).
# This is reset on every /search call and persists only while the bot runs.
_search_cache: dict = {}


# =============================================================
# 🖱️  HELPERS: build summary + full-text markups
# =============================================================

def _summary_markup(note_idx: int) -> types.InlineKeyboardMarkup:
    """Returns an inline keyboard with 'Show full text' button."""
    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton(
        text="📋 Показати повний текст",
        callback_data=f"full_{note_idx}"
    ))
    return markup


def _fulltext_markup(note_idx: int) -> types.InlineKeyboardMarkup:
    """Returns an inline keyboard with 'Delete note' button."""
    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton(
        text="🗑️ Видалити нотатку",
        callback_data=f"del_{note_idx}"
    ))
    return markup


def _send_summary(bot_instance, chat_id: int, note: dict,
                  display_index: int, note_idx: int) -> None:
    """Sends the AI summary card with a 'Show full text' button."""
    ai_summary = note.get("ai_summary", "").strip()

    header = (
        f"{'=' * 25}\n"
        f"Нотатка #{display_index}: {note.get('title', '')}\n"
        f"Дата: {note.get('date', '')}\n"
        f"{'=' * 25}\n\n"
    )
    smart_send(bot_instance, chat_id,
               header + (ai_summary or "AI-вижимка відсутня."),
               reply_markup=_summary_markup(note_idx))


def _send_full_text(bot_instance, chat_id: int, note: dict,
                    display_index: int, note_idx: int) -> None:
    """Sends the full original text with a 'Delete' button."""
    original = note.get("original_text") or note.get("full_text", "")
    header   = (
        f"{'=' * 25}\n"
        f"Повний текст нотатки #{display_index}\n"
        f"Заголовок: {note.get('title', '')}\n"
        f"Дата: {note.get('date', '')}\n"
        f"{'=' * 25}\n\n"
    )
    smart_send(bot_instance, chat_id,
               header + original,
               reply_markup=_fulltext_markup(note_idx))


# =============================================================
# 🖱️  CALLBACK: note button → AI summary
#     Triggered by /list buttons (prefix "note_")
# =============================================================

@bot.callback_query_handler(func=lambda call: call.data.startswith("note_"))
def handle_note_callback(call):
    """
    Tapping a /list button → sends AI summary + 'Show full text' button.
    call.data: "note_<0-based-index-in-user's-full-list>"
    Privacy: looks up only call.from_user.id's notes.
    """
    user_id  = call.from_user.id
    note_idx = int(call.data.split("_")[1])
    notes    = get_user_notes(user_id)

    if note_idx >= len(notes):
        bot.answer_callback_query(call.id, "Ця нотатка вже не існує.")
        return

    note          = notes[note_idx]
    display_index = note_idx + 1
    bot.answer_callback_query(call.id, f"Відкриваю нотатку #{display_index}...")

    # Generate summary on-the-fly for old/migrated notes that lack one
    if not note.get("ai_summary", "").strip():
        bot.send_message(call.message.chat.id,
                         "Генерую AI-вижимку... ⏳")
        original = note.get("original_text") or note.get("full_text", "")
        note["ai_summary"] = get_ai_summary(original)
        if "original_text" not in note:
            note["original_text"] = original
        notes[note_idx] = note
        save_user_notes(user_id, notes)

    _send_summary(bot, call.message.chat.id, note, display_index, note_idx)


# =============================================================
# 🖱️  CALLBACK: search result button → AI summary
#     Triggered by /search buttons (prefix "snote_")
# =============================================================

@bot.callback_query_handler(func=lambda call: call.data.startswith("snote_"))
def handle_search_note_callback(call):
    """
    Tapping a /search result button → sends AI summary.
    call.data: "snote_<0-based-index-in-search-results>"
    Uses _search_cache to find the original note's index in the full list,
    so 'full_' and 'del_' buttons work correctly afterward.
    """
    user_id   = call.from_user.id
    match_idx = int(call.data.split("_")[1])

    cached = _search_cache.get(user_id, [])
    if match_idx >= len(cached):
        bot.answer_callback_query(call.id, "Результат пошуку застарів. Виконай /search знову.")
        return

    matched_note = cached[match_idx]

    # Find this note's real index in the user's full list (needed for full_/del_)
    notes     = get_user_notes(user_id)
    real_idx  = next(
        (i for i, n in enumerate(notes)
         if n.get("date") == matched_note.get("date")
         and n.get("title") == matched_note.get("title")),
        None
    )

    if real_idx is None:
        bot.answer_callback_query(call.id, "Нотатку не знайдено — можливо, вона вже видалена.")
        return

    display_index = real_idx + 1
    bot.answer_callback_query(call.id, f"Відкриваю нотатку #{display_index}...")
    _send_summary(bot, call.message.chat.id,
                  notes[real_idx], display_index, real_idx)


# =============================================================
# 🖱️  CALLBACK: "Show full text" button
#     Triggered by "full_<idx>" from summary card
# =============================================================

@bot.callback_query_handler(func=lambda call: call.data.startswith("full_"))
def handle_full_text_callback(call):
    """
    Sends the complete original text via Smart Chunking.
    Also shows a 'Delete' button under the last chunk.
    call.data: "full_<0-based-index>"
    """
    user_id  = call.from_user.id
    note_idx = int(call.data.split("_")[1])
    notes    = get_user_notes(user_id)

    if note_idx >= len(notes):
        bot.answer_callback_query(call.id, "Ця нотатка вже не існує.")
        return

    display_index = note_idx + 1
    bot.answer_callback_query(call.id, f"Завантажую повний текст #{display_index}...")
    _send_full_text(bot, call.message.chat.id,
                    notes[note_idx], display_index, note_idx)


# =============================================================
# 🗑️  CALLBACK: "Delete note" button
#     Triggered by "del_<idx>" from full-text card
# =============================================================

@bot.callback_query_handler(func=lambda call: call.data.startswith("del_"))
def handle_delete_callback(call):
    """
    Deletes a specific note from the user's list.
    Privacy: only the note owner can delete it (enforced by user_id lookup).
    call.data: "del_<0-based-index>"

    After deletion, all subsequent indices shift down by 1 — any old
    inline buttons from a previous /list are now stale.
    The bot informs the user to run /list again for a fresh keyboard.
    """
    user_id  = call.from_user.id
    note_idx = int(call.data.split("_")[1])
    notes    = get_user_notes(user_id)

    if note_idx >= len(notes):
        bot.answer_callback_query(call.id, "Ця нотатка вже не існує.")
        return

    deleted_title = notes[note_idx].get("title", "")

    # Remove the note from the list and persist
    notes.pop(note_idx)
    save_user_notes(user_id, notes)

    bot.answer_callback_query(call.id, "Нотатку видалено!")
    bot.send_message(
        call.message.chat.id,
        f"Нотатку видалено!\n\n"
        f"Заголовок: {deleted_title}\n"
        f"Залишилось нотаток: {len(notes)}\n\n"
        f"Виклич /list, щоб побачити оновлений список."
    )


# =============================================================
# 💬  TEXT MESSAGE HANDLER — saves note + AI summary
# =============================================================

@bot.message_handler(func=lambda msg: msg.text is not None)
def handle_text_message(message):
    """
    Handles all plain text (non-command) messages.
    Saves the note under message.from_user.id and sends an AI summary.
    """
    user_id   = message.from_user.id
    user_text = message.text

    bot.send_message(message.chat.id,
                     "Зберігаю нотатку та генерую AI-вижимку... ⏳")

    try:
        note, total = create_and_save_note(user_id, user_text)
        confirm = (
            f"Нотатку збережено! (#{total})\n"
            f"Заголовок: {note['title']}\n"
            f"Дата: {note['date']}\n\n"
            f"{'─' * 25}\n"
            f"AI-ВИЖИМКА:\n"
            f"{'─' * 25}\n\n"
            f"{note['ai_summary']}"
        )
        smart_send(bot, message.chat.id, confirm)
    except Exception as e:
        print(f"[ERROR] save note user={user_id}: {e}")
        bot.send_message(message.chat.id,
                         f"Виникла помилка при збереженні нотатки:\n{e}")


# =============================================================
# 🚀  ENTRY POINT
# =============================================================

if __name__ == "__main__":
    print("[BOT] Smart Notes Bot v5.0 starting...")
    print(f"[BOT] Gemini primary  : {GEMINI_MODEL}")
    print(f"[BOT] Gemini fallback : {GEMINI_MODEL_FALLBACK}")
    print(f"[BOT] Notes file      : {NOTES_FILE}")

    migrate_if_needed()

    print("[BOT] Running. Press Ctrl+C to stop.\n")

    bot.infinity_polling(
        none_stop=True,
        allowed_updates=["message", "callback_query"]
    )
