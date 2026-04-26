import asyncio
import logging
from datetime import datetime, timedelta
from typing import Optional, Tuple, List

import aiosqlite
from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ChatPermissions,
    constants,
)
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ConversationHandler,
    ContextTypes,
    filters,
)
from telegram.helpers import escape_markdown

# ---------- Настройки ----------
TOKEN = "8728716302:AAHMOdsrNtLFkWV9tfFXLyztLEqWyI7DoXc"               # Токен бота
DATABASE = "vanrise.db"                # Файл базы
GROUP_ID = -1003622780898             # ID группы сервера (можно получить через @getidsbot)
ADMIN_ID = 8511339565                  # Telegram ID администратора для админ-команд
INITIAL_BALANCE = 0                   # Стартовые V‑Coin
REFERRAL_BONUS = 5                    # Бонус за приведённого друга
VCOIN_PRICE = {                        # Рублёвые цены пополнения
    50: 100,
    100: 200,
    200: 450,
    500: 1200,
    1000: 2500,
}

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ---------- Состояния для ConversationHandler ----------
NICKNAME = 0

# ---------- База данных ----------
DB_INIT = """
CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    username TEXT,
    minecraft_nick TEXT,
    bio TEXT DEFAULT '',
    hours INTEGER DEFAULT 0,
    clan TEXT DEFAULT '',
    registered_at TEXT,
    balance INTEGER DEFAULT 0,
    referrer_id INTEGER,
    is_approved INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS achievements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    achievement_key TEXT,
    awarded_at TEXT,
    UNIQUE(user_id, achievement_key)
);

CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    type TEXT,                  -- 'topup', 'purchase', 'transfer_in', 'transfer_out', 'referral_bonus'
    amount INTEGER,
    description TEXT,
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS shop_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT,
    item_name TEXT,
    price INTEGER,
    description TEXT
);
"""

# Предустановленные товары
DEFAULT_SHOP_ITEMS = [
    ("prefix", "⚡ Легенда", 50, "Префикс [Легенда] перед ником"),
    ("prefix", "🔥 Огненный", 70, "Префикс [Огненный]"),
    ("prefix", "💎 Алмазный", 100, "Префикс [Алмазный]"),
    ("hat", "🎩 Цилиндр", 80, "Высокий чёрный цилиндр"),
    ("hat", "👑 Корона", 150, "Золотая корона"),
    ("hat", "🎃 Тыква", 30, "Светящаяся тыква на голову"),
    ("particle", "✨ Звёзды", 60, "Разноцветные звёздочки вокруг"),
    ("particle", "🌧️ Дождь", 40, "След дождя за игроком"),
    ("particle", "🔥 Пламя", 90, "Языки пламени вокруг"),
]

# Достижения (ключ, описание, условие проверки)
ACHIEVEMENTS = [
    ("first_registration", "Пройти регистрацию на сервере", lambda data: True),
    ("bio_filled", "Заполнить биографию", lambda data: bool(data.get("bio"))),
    ("hundred_hours", "Наиграть 100 часов", lambda data: data.get("hours", 0) >= 100),
    ("clan_member", "Вступить в клан", lambda data: bool(data.get("clan"))),
    ("master_referrer", "Пригласить 5 друзей", lambda data: data.get("referral_count", 0) >= 5),
    ("shopaholic", "Купить предмет в магазине", lambda data: True),  # вызывается при покупке
    ("rich", "Накопить 1000 V‑Coin", lambda data: data.get("balance", 0) >= 1000),
]

# ---------- Вспомогательные функции ----------
def escape_md2(text: str) -> str:
    return escape_markdown(text, version=2)

async def db_execute(sql: str, params: tuple = ()) -> None:
    async with aiosqlite.connect(DATABASE) as db:
        await db.execute(sql, params)
        await db.commit()

async def db_fetch(sql: str, params: tuple = ()) -> list:
    async with aiosqlite.connect(DATABASE) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(sql, params) as cursor:
            return await cursor.fetchall()

async def db_fetchone(sql: str, params: tuple = ()):
    rows = await db_fetch(sql, params)
    return rows[0] if rows else None

async def init_db():
    await db_execute(DB_INIT)
    # Проверяем наличие товаров, если пусто – заполняем
    items = await db_fetch("SELECT COUNT(*) as cnt FROM shop_items")
    if items[0]["cnt"] == 0:
        for cat, name, price, desc in DEFAULT_SHOP_ITEMS:
            await db_execute(
                "INSERT INTO shop_items (category, item_name, price, description) VALUES (?,?,?,?)",
                (cat, name, price, desc),
            )

def user_card(user: dict) -> str:
    """Формирует красивую карточку игрока."""
    bio = user["bio"] if user["bio"] else "—"
    clan = user["clan"] if user["clan"] else "—"
    hours = user["hours"]
    reg_date = user["registered_at"][:10]
    ref_code = f"REF{user['user_id']}"
    card = (
        "```\n"
        "┌─────────── Карточка игрока ───────────┐\n"
        f"│ Ник: {user['minecraft_nick'] or 'Не указан':<31}│\n"
        f"│ Био: {bio:<33}│\n"
        f"│ Часы: {hours:<32}│\n"
        f"│ Клан: {clan:<33}│\n"
        f"│ Регистрация: {reg_date:<25}│\n"
        f"│ Реф.код: {ref_code:<29}│\n"
        "└────────────────────────────────────────┘\n"
        "```"
    )
    return card

# ---------- Обработчики команд ----------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    user_id = user.id
    # Проверяем, есть ли пользователь в базе
    db_user = await db_fetchone("SELECT * FROM users WHERE user_id=?", (user_id,))
    if db_user and db_user["is_approved"]:
        await update.message.reply_text(
            f"🎮 Добро пожаловать обратно, {db_user['minecraft_nick']}!\n"
            "Используй /help для списка команд.",
        )
        return ConversationHandler.END

    # Если регистрация не пройдена, предлагаем ввести ник
    # Проверяем реферальный параметр
    referrer_id = None
    if context.args and context.args[0].startswith("REF"):
        try:
            referrer_id = int(context.args[0][3:])
        except:
            pass

    context.user_data["referrer_id"] = referrer_id
    await update.message.reply_text(
        "🌍 Добро пожаловать на сервер **VanRise** — ванила\+ с душой\!\n\n"
        "Для игры на сервере необходима регистрация\.\n"
        "Пожалуйста, отправь **никнейм в Minecraft** одним сообщением:",
        parse_mode="MarkdownV2",
    )
    return NICKNAME

async def receive_nickname(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    nick = update.message.text.strip()
    if len(nick) < 2 or len(nick) > 16:
        await update.message.reply_text("❌ Никнейм должен быть от 2 до 16 символов. Попробуй ещё раз:")
        return NICKNAME

    user_id = user.id
    username = user.username or "unknown"
    now = datetime.now().isoformat()
    referrer_id = context.user_data.get("referrer_id")

    # Создаём запись
    await db_execute(
        "INSERT OR REPLACE INTO users (user_id, username, minecraft_nick, registered_at, balance, referrer_id, is_approved) "
        "VALUES (?, ?, ?, ?, ?, ?, 1)",
        (user_id, username, nick, now, INITIAL_BALANCE, referrer_id),
    )

    # Если был реферер, начисляем бонус
    if referrer_id and referrer_id != user_id:
        # Проверяем, не получил ли он уже бонус за этого пользователя
        already = await db_fetchone(
            "SELECT * FROM transactions WHERE user_id=? AND type='referral_bonus' AND description LIKE ?",
            (referrer_id, f"реферал {user_id}%"),
        )
        if not already:
            await db_execute(
                "UPDATE users SET balance = balance + ? WHERE user_id=?",
                (REFERRAL_BONUS, referrer_id),
            )
            await db_execute(
                "INSERT INTO transactions (user_id, type, amount, description, created_at) VALUES (?, 'referral_bonus', ?, ?, ?)",
                (referrer_id, REFERRAL_BONUS, f"Бонус за приглашённого {nick} (ID {user_id})", now),
            )
            try:
                await context.bot.send_message(
                    referrer_id,
                    f"🎁 Вы получили {REFERRAL_BONUS} V‑Coin за приглашённого игрока {nick}!",
                )
            except:
                pass

    # Разблокируем пользователя в группе (если бот администратор)
    if GROUP_ID:
        try:
            await context.bot.restrict_chat_member(
                GROUP_ID,
                user_id,
                permissions=ChatPermissions.all_permissions(),
            )
        except Exception as e:
            logger.warning(f"Не удалось разблокировать пользователя {user_id}: {e}")

    # Выдаём первое достижение
    await award_achievement(user_id, "first_registration")

    await update.message.reply_text(
        f"✅ Регистрация пройдена, {nick}!\n"
        "Теперь ты можешь общаться в чате сервера и использовать все возможности.\n\n"
        "🎮 Команды:\n"
        "/profile — твоя карточка\n"
        "/balance — баланс V‑Coin\n"
        "/shop — магазин\n"
        "/referral — реферальная программа\n"
        "/server — о сервере\n"
        "/help — помощь",
    )
    return ConversationHandler.END

async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Регистрация отменена.")
    return ConversationHandler.END

async def profile(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    db_user = await db_fetchone("SELECT * FROM users WHERE user_id=?", (user_id,))
    if not db_user or not db_user["is_approved"]:
        await update.message.reply_text("Сначала пройди регистрацию: /start")
        return

    card = user_card(db_user)
    await update.message.reply_text(
        card,
        parse_mode="MarkdownV2",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("✏️ Изменить био", callback_data="edit_bio"),
             InlineKeyboardButton("⏱️ Часы", callback_data="edit_hours")],
            [InlineKeyboardButton("⚔️ Клан", callback_data="edit_clan")],
        ]),
    )

async def achievements_list(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    db_user = await db_fetchone("SELECT * FROM users WHERE user_id=?", (user_id,))
    if not db_user or not db_user["is_approved"]:
        await update.message.reply_text("Сначала /start")
        return

    rows = await db_fetch("SELECT achievement_key, awarded_at FROM achievements WHERE user_id=?", (user_id,))
    earned = {row["achievement_key"] for row in rows}
    text = "🏆 **Достижения**\n\n"
    for key, desc, _ in ACHIEVEMENTS:
        status = "✅" if key in earned else "⬜"
        text += f"{status} {desc}\n"
    await update.message.reply_text(text, parse_mode="MarkdownV2")

async def balance_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    db_user = await db_fetchone("SELECT balance FROM users WHERE user_id=?", (user_id,))
    if not db_user:
        await update.message.reply_text("Сначала /start")
        return
    await update.message.reply_text(f"💰 Твой баланс: **{db_user['balance']} V‑Coin**", parse_mode="MarkdownV2")

async def history_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    transactions = await db_fetch(
        "SELECT * FROM transactions WHERE user_id=? ORDER BY created_at DESC LIMIT 10",
        (user_id,),
    )
    if not transactions:
        await update.message.reply_text("История операций пуста.")
        return
    msg = "📋 **Последние операции:**\n"
    for t in transactions:
        sign = "+" if t["amount"] > 0 else ""
        date = t["created_at"][:16].replace("T", " ")
        msg += f"`{date}` — {t['type']}: {sign}{t['amount']} V‑Coin ({t['description']})\n"
    await update.message.reply_text(msg, parse_mode="MarkdownV2")

async def transfer_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not context.args or len(context.args) < 2:
        await update.message.reply_text("Использование: `/transfer @username сумма`")
        return
    target_username = context.args[0].lstrip("@")
    try:
        amount = int(context.args[1])
        if amount <= 0:
            raise ValueError
    except:
        await update.message.reply_text("Сумма должна быть положительным целым числом.")
        return

    sender = await db_fetchone("SELECT * FROM users WHERE user_id=? AND is_approved=1", (user.id,))
    if not sender:
        await update.message.reply_text("Ты не зарегистрирован.")
        return
    if sender["balance"] < amount:
        await update.message.reply_text("Недостаточно V‑Coin.")
        return

    # Ищем получателя по username
    receiver = await db_fetchone("SELECT * FROM users WHERE username=? AND is_approved=1", (target_username,))
    if not receiver:
        await update.message.reply_text("Пользователь с таким Telegram username не найден или не зарегистрирован на сервере.")
        return

    now = datetime.now().isoformat()
    await db_execute("UPDATE users SET balance = balance - ? WHERE user_id=?", (amount, user.id))
    await db_execute("UPDATE users SET balance = balance + ? WHERE user_id=?", (amount, receiver["user_id"]))
    await db_execute(
        "INSERT INTO transactions (user_id, type, amount, description, created_at) VALUES (?, 'transfer_out', ?, ?, ?)",
        (user.id, -amount, f"Перевод игроку {receiver['minecraft_nick']}", now),
    )
    await db_execute(
        "INSERT INTO transactions (user_id, type, amount, description, created_at) VALUES (?, 'transfer_in', ?, ?, ?)",
        (receiver["user_id"], amount, f"Перевод от {sender['minecraft_nick']}", now),
    )
    await update.message.reply_text(f"✅ Переведено {amount} V‑Coin игроку {receiver['minecraft_nick']}.")
    try:
        await context.bot.send_message(
            receiver["user_id"],
            f"💸 Получен перевод **{amount} V‑Coin** от {sender['minecraft_nick']}.",
        )
    except:
        pass

async def topup_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (
        "💳 **Пополнение V‑Coin**\n\n"
        "Для пополнения переведи нужную сумму на карту/кошелёк и отправь скриншот администратору.\n"
        "Курсы пополнения:\n"
    )
    for rub, vc in VCOIN_PRICE.items():
        text += f"– {rub}₽ = {vc} V‑Coin\n"
    text += "\nСвяжись с @admin\_username для уточнения реквизитов."
    await update.message.reply_text(text, parse_mode="MarkdownV2")

# Админ‑команда для тестового начисления
async def add_coins(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Недостаточно прав.")
        return
    if not context.args or len(context.args) < 2:
        await update.message.reply_text("Использование: `/addcoins user_id сумма`")
        return
    try:
        target_id = int(context.args[0])
        amount = int(context.args[1])
    except:
        await update.message.reply_text("Неверный формат.")
        return
    await db_execute("UPDATE users SET balance = balance + ? WHERE user_id=?", (amount, target_id))
    await db_execute(
        "INSERT INTO transactions (user_id, type, amount, description, created_at) VALUES (?, 'topup', ?, ?, ?)",
        (target_id, amount, f"Административное пополнение {amount} V‑Coin", datetime.now().isoformat()),
    )
    await update.message.reply_text(f"✅ Начислено {amount} V‑Coin пользователю {target_id}.")
    try:
        await context.bot.send_message(target_id, f"💰 На баланс зачислено **{amount} V‑Coin** администратором.")
    except:
        pass

async def shop_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    keyboard = [
        [InlineKeyboardButton("🏷️ Префиксы", callback_data="shop_cat_prefix"),
         InlineKeyboardButton("🎩 Шляпы", callback_data="shop_cat_hat")],
        [InlineKeyboardButton("✨ Партиклы", callback_data="shop_cat_particle")],
    ]
    await update.message.reply_text(
        "🛒 **Магазин VanRise**\nВыбери категорию:",
        parse_mode="MarkdownV2",
        reply_markup=InlineKeyboardMarkup(keyboard),
    )

async def shop_category_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    cat = query.data.replace("shop_cat_", "")
    items = await db_fetch("SELECT * FROM shop_items WHERE category=?", (cat,))
    if not items:
        await query.edit_message_text("В этой категории пока нет товаров.")
        return
    keyboard = [
        [InlineKeyboardButton(f"{item['item_name']} — {item['price']} VC", callback_data=f"buy_{item['id']}")]
        for item in items
    ]
    keyboard.append([InlineKeyboardButton("« Назад", callback_data="shop_main")])
    await query.edit_message_text(
        f"Категория *{cat}*\. Выбери товар:",
        parse_mode="MarkdownV2",
        reply_markup=InlineKeyboardMarkup(keyboard),
    )

async def buy_item_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    item_id = int(query.data.split("_")[1])
    user_id = query.from_user.id

    user = await db_fetchone("SELECT balance, minecraft_nick FROM users WHERE user_id=?", (user_id,))
    if not user:
        await query.answer("Сначала зарегистрируйся!", show_alert=True)
        return

    item = await db_fetchone("SELECT * FROM shop_items WHERE id=?", (item_id,))
    if not item:
        await query.answer("Товар не найден.", show_alert=True)
        return

    if user["balance"] < item["price"]:
        await query.answer(f"Недостаточно V‑Coin. Нужно {item['price']}, у тебя {user['balance']}.", show_alert=True)
        return

    # Покупка
    now = datetime.now().isoformat()
    await db_execute(
        "UPDATE users SET balance = balance - ? WHERE user_id=?",
        (item["price"], user_id),
    )
    await db_execute(
        "INSERT INTO transactions (user_id, type, amount, description, created_at) VALUES (?, 'purchase', ?, ?, ?)",
        (user_id, -item["price"], f"Покупка: {item['item_name']}", now),
    )
    # Выдаём достижение shopaholic
    await award_achievement(user_id, "shopaholic")

    await query.edit_message_text(
        f"✅ Ты приобрёл **{item['item_name']}** за {item['price']} V‑Coin!\n"
        f"🎁 Спасибо за поддержку сервера, {user['minecraft_nick']}!",
        parse_mode="MarkdownV2",
    )

async def shop_main_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    keyboard = [
        [InlineKeyboardButton("🏷️ Префиксы", callback_data="shop_cat_prefix"),
         InlineKeyboardButton("🎩 Шляпы", callback_data="shop_cat_hat")],
        [InlineKeyboardButton("✨ Партиклы", callback_data="shop_cat_particle")],
    ]
    await query.edit_message_text(
        "🛒 **Магазин VanRise**\nВыбери категорию:",
        parse_mode="MarkdownV2",
        reply_markup=InlineKeyboardMarkup(keyboard),
    )

async def referral_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    bot = context.bot
    ref_link = f"https://t.me/{bot.username}?start=REF{user_id}"
    await update.message.reply_text(
        f"👥 **Реферальная программа**\n"
        f"Приглашай друзей на сервер VanRise и получай по {REFERRAL_BONUS} V‑Coin за каждого!\n\n"
        f"🔗 Твоя реферальная ссылка:\n`{ref_link}`\n\n"
        f"Просто отправь её другу. Когда он зарегистрируется, бот начислит тебе бонус.",
        parse_mode="MarkdownV2",
    )

async def server_info(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (
        "🌍 **Сервер VanRise — Ванила+**\n\n"
        "```\n"
        "Версия: Minecraft 1.21\n"
        "Режим: Выживание с элементами RPG\n"
        "IP: play.vanrise.ru\n"
        "Сайт: vanrise.ru\n"
   