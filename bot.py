import logging
import os
from pathlib import Path

from dotenv import load_dotenv
from telegram import (BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton,
                      ReplyKeyboardMarkup, Update)
from telegram.error import BadRequest
from telegram.ext import (Application, ApplicationHandlerStop, CallbackQueryHandler,
                          CommandHandler, MessageHandler, TypeHandler, filters)

from expenses import (CATEGORIES, Store, guess_category, parse_amount, parse_expense,
                      period_start)

HERE = Path(__file__).parent
load_dotenv(HERE / ".env")
CURRENCY = os.getenv("CURRENCY", "$")
ALLOWED = {int(x) for x in os.getenv("ALLOWED_USERS", "").split(",") if x.strip()}

HELP = """👋 Tap a button below to get started.

➕ Add expense - I'll ask you for the details
📊 Summary - today, this week or this month
🧾 Recent - view, edit or delete expenses
🎯 Budget - set a monthly limit
📤 Export - download everything as CSV

Shortcut: just send "12.50 lunch" or "taxi 8" at any time."""

ADD, SUMMARY, RECENT, BUDGET, EXPORT, HELP_BUTTON = (
    "➕ Add expense", "📊 Summary", "🧾 Recent", "🎯 Budget", "📤 Export", "❓ Help")
MENU = ReplyKeyboardMarkup(
    [[KeyboardButton(ADD)], [KeyboardButton(SUMMARY), KeyboardButton(RECENT)],
     [KeyboardButton(BUDGET), KeyboardButton(EXPORT)], [KeyboardButton(HELP_BUTTON)]],
    resize_keyboard=True, is_persistent=True)
ICONS = {"Food": "🍔", "Transport": "🚕", "Bills": "💡", "Shopping": "🛍", "Health": "💊",
         "Fun": "🎉", "Other": "📦"}
PERIODS = {"today": "Today", "week": "This week", "month": "This month"}

store = None  # opened in main()


def money(cents):
    sign = "-" if cents < 0 else ""
    return f"{sign}{CURRENCY}{abs(cents) / 100:,.2f}"


def budget_line(user):
    budget = store.budget(user)
    if budget is None:
        return ""
    spent = sum(c for _, c in store.by_category(user, period_start("month")))
    if spent > budget:
        return f"\n⚠️ Over this month's budget by {money(spent - budget)}"
    return f"\nBudget left this month: {money(budget - spent)} of {money(budget)}"


def label(category):
    return f"{ICONS.get(category, '📦')} {category}"


def expense_text(expense):
    cents, category, note = expense
    return f"✅ {money(cents)} · {label(category)}" + (f" · {note}" if note else "")


def keyboard(*rows):
    """Each row is a list of (text, callback_data) pairs."""
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(text, callback_data=data) for text, data in row] for row in rows])


CANCEL = keyboard([("✖️ Cancel", "cancel")])


def expense_keyboard(expense_id):
    return keyboard([("🏷 Category", f"pick:{expense_id}"), ("✏️ Note", f"note:{expense_id}")],
                    [("🗑 Delete", f"askdel:{expense_id}")])


def category_keyboard(expense_id):
    buttons = [(label(c), f"cat:{expense_id}:{c}") for c in CATEGORIES]
    return keyboard(*[buttons[i:i + 2] for i in range(0, len(buttons), 2)])


def summary_view(user, period):
    rows = store.by_category(user, period_start(period))
    tabs = keyboard([(f"• {name} •" if key == period else name, f"sum:{key}")
                     for key, name in PERIODS.items()])
    if not rows:
        return f"📊 {PERIODS[period]}: nothing spent yet." + budget_line(user), tabs
    total = sum(c for _, c in rows)
    lines = [f"📊 {PERIODS[period]}: {money(total)}"]
    for category, c in rows:
        filled = max(1, round(10 * c / total))
        lines.append(f"\n{label(category)}: {money(c)} ({c / total:.0%})\n"
                     + "▓" * filled + "░" * (10 - filled))
    return "\n".join(lines) + "\n" + budget_line(user), tabs


def recent_view(user):
    rows = store.recent(user)
    if not rows:
        return f"No expenses yet. Tap {ADD} to log one.", None
    return "🧾 Last expenses. Tap one to edit or delete it:", keyboard(*[
        [(f"{day[5:]} · {money(c)} · {ICONS.get(cat, '📦')} {note or cat}"[:60], f"open:{i}")]
        for i, day, c, cat, note in rows])


def budget_view(user):
    text = budget_line(user).strip() or "🎯 No monthly budget yet. Pick one:"
    rows = [[(f"{CURRENCY}{n:,}", f"bud:{n}") for n in (100, 250, 500)],
            [(f"{CURRENCY}{n:,}", f"bud:{n}") for n in (1000, 2000, 5000)],
            [("✏️ Other amount", "bud:other")]]
    if store.budget(user) is not None:
        rows[-1].append(("🗑 Remove", "bud:off"))
    return text, keyboard(*rows)


async def guard(update, context):
    """Runs before every other handler and blocks users who are not on the allowlist."""
    user = update.effective_user
    if user is None:
        raise ApplicationHandlerStop
    if ALLOWED and user.id not in ALLOWED:
        if update.message:
            await update.message.reply_text(f"This bot is private. Your user ID is {user.id}.")
        raise ApplicationHandlerStop


async def start(update, context):
    context.user_data.clear()
    await update.message.reply_text(f"{HELP}\n\nYour user ID: {update.effective_user.id}",
                                    reply_markup=MENU)


async def ask_amount(update, context):
    context.user_data["waiting"] = "amount"
    await update.message.reply_text("💵 How much did you spend? (for example 12.50)",
                                    reply_markup=CANCEL)


async def on_text(update, context):
    """A menu button, an answer to a question the bot asked, or a new expense."""
    text = update.message.text.strip()
    waiting = context.user_data.pop("waiting", None)  # menu buttons also cancel a question
    if text in MENU_ACTIONS:
        await MENU_ACTIONS[text](update, context)
        return
    user = update.effective_user.id
    if waiting == "budget":
        cents = parse_amount(text)
        if cents is None:
            context.user_data["waiting"] = waiting
            await update.message.reply_text("Please send just a number, for example 750.",
                                            reply_markup=CANCEL)
            return
        store.set_budget(user, cents)
        await update.message.reply_text("🎯 Budget saved." + budget_line(user))
        return
    if isinstance(waiting, int):  # the ID of the expense whose note was asked for
        if store.get(user, waiting) is None:
            await update.message.reply_text("That expense was already deleted.")
            return
        store.set_note(user, waiting, text)
        await update.message.reply_text(expense_text(store.get(user, waiting)),
                                        reply_markup=expense_keyboard(waiting))
        return
    parsed = parse_expense(text)
    if not parsed:
        if waiting:
            context.user_data["waiting"] = waiting
        await update.message.reply_text(
            "I couldn't read an amount. Try 12.50, or 12.50 lunch.",
            reply_markup=CANCEL if waiting else MENU)
        return
    cents, note = parsed
    category = guess_category(note)
    expense_id = store.add(user, cents, category, note)
    saved = expense_text((cents, category, note)) + budget_line(user)
    if category == "Other":
        await update.message.reply_text(saved + "\n\nWhat was it for?",
                                        reply_markup=category_keyboard(expense_id))
    else:
        await update.message.reply_text(saved, reply_markup=expense_keyboard(expense_id))


async def button(update, context):
    query = update.callback_query
    await query.answer()
    try:
        await handle_button(query, update.effective_user.id, context)
    except BadRequest as error:
        # Tapping the button for what is already shown changes nothing; that is fine
        if "not modified" not in str(error).lower():
            raise


async def handle_button(query, user, context):
    action, _, value = query.data.partition(":")
    context.user_data.pop("waiting", None)
    if action == "cancel":
        await query.edit_message_text("Cancelled.")
    elif action == "sum" and value in PERIODS:
        text, markup = summary_view(user, value)
        await query.edit_message_text(text, reply_markup=markup)
    elif action == "recent":
        text, markup = recent_view(user)
        await query.edit_message_text(text, reply_markup=markup)
    elif action == "bud":
        if value == "other":
            context.user_data["waiting"] = "budget"
            await query.edit_message_text("🎯 Send your monthly budget (for example 750)",
                                          reply_markup=CANCEL)
            return
        store.set_budget(user, None if value == "off" else parse_amount(value))
        text, markup = budget_view(user)
        await query.edit_message_text(text, reply_markup=markup)
    elif action in ("open", "pick", "cat", "note", "askdel", "del"):
        raw_id, _, category = value.partition(":")
        await expense_button(query, user, context, action, int(raw_id), category)


async def expense_button(query, user, context, action, expense_id, category):
    expense = store.get(user, expense_id)
    if expense is None:
        await query.edit_message_text("That expense was already deleted.")
        return
    if action == "pick":
        await query.edit_message_text(expense_text(expense) + "\n\nPick a category:",
                                      reply_markup=category_keyboard(expense_id))
    elif action == "note":
        context.user_data["waiting"] = expense_id
        await query.edit_message_text(expense_text(expense) + "\n\n✏️ Send the new note:",
                                      reply_markup=CANCEL)
    elif action == "askdel":
        await query.edit_message_text(
            expense_text(expense) + "\n\nDelete this expense?",
            reply_markup=keyboard([("🗑 Yes, delete", f"del:{expense_id}"),
                                   ("↩️ Keep", f"open:{expense_id}")]))
    elif action == "del":
        store.delete(user, expense_id)
        await query.edit_message_text(f"🗑 Deleted {money(expense[0])} {expense[2]}".rstrip(),
                                      reply_markup=keyboard([("🧾 Recent", "recent")]))
    else:  # "open", or "cat" with the chosen category
        if action == "cat" and category in CATEGORIES:
            store.set_category(user, expense_id, category)
            expense = store.get(user, expense_id)
        await query.edit_message_text(expense_text(expense) + budget_line(user),
                                      reply_markup=expense_keyboard(expense_id))


async def summary(update, context):
    command = update.message.text.split()[0].lstrip("/").split("@")[0].lower()
    text, markup = summary_view(update.effective_user.id,
                                command if command in PERIODS else "month")
    await update.message.reply_text(text, reply_markup=markup)


async def list_recent(update, context):
    text, markup = recent_view(update.effective_user.id)
    await update.message.reply_text(text, reply_markup=markup)


async def budget(update, context):
    user = update.effective_user.id
    if not context.args:
        await show_budget(update, context)
        return
    if context.args[0].lower() == "off":
        store.set_budget(user, None)
        await update.message.reply_text("Budget removed.")
        return
    cents = parse_amount(context.args[0])
    if cents is None:
        await update.message.reply_text("Usage: /budget 500 or /budget off")
        return
    store.set_budget(user, cents)
    await update.message.reply_text("Budget saved." + budget_line(user))


async def export(update, context):
    await update.message.reply_document(store.export_csv(update.effective_user.id),
                                        filename="expenses.csv")


async def show_budget(update, context):
    text, markup = budget_view(update.effective_user.id)
    await update.message.reply_text(text, reply_markup=markup)


MENU_ACTIONS = {ADD: ask_amount, SUMMARY: summary, RECENT: list_recent, BUDGET: show_budget,
                EXPORT: export, HELP_BUTTON: start}


async def on_error(update, context):
    logging.error("Error while handling an update", exc_info=context.error)


async def set_menu(app):
    await app.bot.set_my_commands([
        BotCommand("start", "Show the button menu"),
        BotCommand("add", "Add an expense"),
        BotCommand("today", "Spending today"),
        BotCommand("week", "Spending this week"),
        BotCommand("month", "Spending this month"),
        BotCommand("list", "Last 10 expenses"),
        BotCommand("budget", "Set or view monthly budget"),
        BotCommand("export", "Download CSV"),
        BotCommand("help", "How to use the bot"),
    ])


def build_app(token):
    app = Application.builder().token(token).post_init(set_menu).build()
    new = filters.UpdateType.MESSAGE  # ignore edited messages, which would be logged twice
    app.add_handler(TypeHandler(Update, guard), group=-1)
    app.add_handler(CommandHandler(["start", "help"], start, new))
    app.add_handler(CommandHandler(["today", "week", "month"], summary, new))
    app.add_handler(CommandHandler("list", list_recent, new))
    app.add_handler(CommandHandler("add", ask_amount, new))
    app.add_handler(CommandHandler("budget", budget, new))
    app.add_handler(CommandHandler("export", export, new))
    app.add_handler(CallbackQueryHandler(button))
    app.add_handler(MessageHandler(new & filters.TEXT & ~filters.COMMAND, on_text))
    app.add_error_handler(on_error)
    return app


def main():
    global store
    logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # its URLs contain the bot token
    token = os.getenv("BOT_TOKEN")
    if not token:
        raise SystemExit("BOT_TOKEN is missing. Copy .env.example to .env and add your token.")
    store = Store(HERE / "expenses.db")
    build_app(token).run_polling()


if __name__ == "__main__":
    main()
