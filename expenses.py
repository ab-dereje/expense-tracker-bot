"""Parsing and storage. Amounts are integer cents, so totals are always exact."""
import csv
import io
import re
import sqlite3
from datetime import date, timedelta

CATEGORIES = {
    "Food": "food lunch dinner breakfast coffee groceries grocery restaurant snack pizza supermarket",
    "Transport": "transport taxi uber bus train fuel gas petrol parking metro flight",
    "Bills": "bills bill rent electricity water internet phone insurance subscription",
    "Shopping": "shopping clothes shoes amazon gift electronics",
    "Health": "health doctor pharmacy medicine gym dentist",
    "Fun": "fun movie cinema netflix game games concert bar beer",
    "Other": "other",
}
_KEYWORDS = {word: cat for cat, words in CATEGORIES.items() for word in words.split()}
MAX_CENTS = 100_000_000_000

_AMOUNT = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:[.,]\d{1,2})?"
_FIRST = re.compile(rf"^({_AMOUNT})(?:\s+(.+))?$", re.S)
_LAST = re.compile(rf"^(.+?)\s+({_AMOUNT})$", re.S)


def parse_amount(text):
    """'12.5', '12,50' or '1,200.00' -> cents, or None if not a positive amount."""
    text = text.strip()
    if not re.fullmatch(_AMOUNT, text, re.A):
        return None
    match = re.fullmatch(r"(.*?)(?:[.,](\d{1,2}))?", text)
    cents = int(match[1].replace(",", "")) * 100 + int((match[2] or "0").ljust(2, "0"))
    return cents if 0 < cents <= MAX_CENTS else None


def parse_expense(text):
    """'12.50 lunch' or 'lunch 12.50' -> (cents, note), or None."""
    text = text.strip()
    if m := _FIRST.match(text):
        amount, note = m[1], m[2] or ""
    elif m := _LAST.match(text):
        amount, note = m[2], m[1]
    else:
        return None
    cents = parse_amount(amount)
    return (cents, " ".join(note.split())[:200]) if cents else None


def guess_category(note):
    for word in re.findall(r"\w+", note.lower()):
        if word in _KEYWORDS:
            return _KEYWORDS[word]
    return "Other"


def period_start(period, today=None):
    today = today or date.today()
    if period == "today":
        return today
    if period == "week":
        return today - timedelta(days=today.weekday())
    if period == "month":
        return today.replace(day=1)
    raise ValueError(period)


class Store:
    """Every query is scoped by user_id, so users never see each other's data."""

    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS expenses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                cents INTEGER NOT NULL,
                category TEXT NOT NULL,
                note TEXT NOT NULL,
                day TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_user_day ON expenses (user_id, day);
            CREATE TABLE IF NOT EXISTS budgets (
                user_id INTEGER PRIMARY KEY, cents INTEGER NOT NULL
            );
        """)

    def add(self, user, cents, category, note, day=None):
        with self.db:
            return self.db.execute(
                "INSERT INTO expenses (user_id, cents, category, note, day) VALUES (?,?,?,?,?)",
                (user, cents, category, note, (day or date.today()).isoformat()),
            ).lastrowid

    def get(self, user, expense_id):
        return self.db.execute(
            "SELECT cents, category, note FROM expenses WHERE user_id=? AND id=?",
            (user, expense_id),
        ).fetchone()

    def set_category(self, user, expense_id, category):
        with self.db:
            self.db.execute("UPDATE expenses SET category=? WHERE user_id=? AND id=?",
                            (category, user, expense_id))

    def set_note(self, user, expense_id, note):
        with self.db:
            self.db.execute("UPDATE expenses SET note=? WHERE user_id=? AND id=?",
                            (" ".join(note.split())[:200], user, expense_id))

    def delete(self, user, expense_id):
        with self.db:
            return self.db.execute("DELETE FROM expenses WHERE user_id=? AND id=?",
                                   (user, expense_id)).rowcount > 0

    def recent(self, user, limit=10):
        return self.db.execute(
            "SELECT id, day, cents, category, note FROM expenses WHERE user_id=? "
            "ORDER BY id DESC LIMIT ?", (user, limit)).fetchall()

    def by_category(self, user, start):
        return self.db.execute(
            "SELECT category, SUM(cents) FROM expenses WHERE user_id=? AND day>=? "
            "GROUP BY category ORDER BY SUM(cents) DESC", (user, start.isoformat())).fetchall()

    def set_budget(self, user, cents):
        with self.db:
            if cents is None:
                self.db.execute("DELETE FROM budgets WHERE user_id=?", (user,))
            else:
                self.db.execute("INSERT OR REPLACE INTO budgets VALUES (?,?)", (user, cents))

    def budget(self, user):
        row = self.db.execute("SELECT cents FROM budgets WHERE user_id=?", (user,)).fetchone()
        return row[0] if row else None

    def export_csv(self, user):
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["id", "date", "amount", "category", "note"])
        for id_, day, cents, category, note in self.db.execute(
                "SELECT id, day, cents, category, note FROM expenses WHERE user_id=? ORDER BY day, id",
                (user,)):
            # A leading quote stops spreadsheets running notes such as "=..." as formulas
            if note.startswith(("=", "+", "-", "@")):
                note = "'" + note
            writer.writerow([id_, day, f"{cents / 100:.2f}", category, note])
        return out.getvalue().encode("utf-8-sig")
