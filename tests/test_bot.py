import asyncio
import sys
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).parent.parent))
import bot
from expenses import Store, guess_category, parse_amount, parse_expense, period_start
from telegram.ext import ApplicationHandlerStop


class ParsingTest(unittest.TestCase):
    def test_expenses(self):
        for text, want in {
            "12.50 lunch": (1250, "lunch"), "lunch 12,5": (1250, "lunch"),
            "8": (800, ""), "1,200 rent": (120000, "rent"),
            "1,200.99 rent": (120099, "rent"), "0.07 gum": (7, "gum"),
            "hello": None, "0 lunch": None, "-5 lunch": None, "12.345 x": None,
        }.items():
            with self.subTest(text):
                self.assertEqual(parse_expense(text), want)

    def test_amount_limits(self):
        self.assertIsNone(parse_amount("9" * 30))
        self.assertIsNone(parse_amount("abc"))

    def test_category(self):
        self.assertEqual(guess_category("Uber home"), "Transport")
        self.assertEqual(guess_category("mystery"), "Other")

    def test_periods(self):
        day = date(2026, 12, 30)  # Wednesday
        self.assertEqual(period_start("week", day), date(2026, 12, 28))
        self.assertEqual(period_start("month", day), date(2026, 12, 1))


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.s = Store(":memory:")

    def tearDown(self):
        self.s.db.close()

    def test_users_are_isolated(self):
        i = self.s.add(1, 500, "Food", "x")
        self.assertIsNone(self.s.get(2, i))
        self.assertFalse(self.s.delete(2, i))
        self.s.set_category(2, i, "Fun")
        self.assertEqual(self.s.get(1, i), (500, "Food", "x"))
        self.assertEqual(self.s.recent(2), [])

    def test_totals_respect_start(self):
        self.s.add(1, 500, "Food", "", date(2026, 11, 30))
        self.s.add(1, 700, "Food", "", date(2026, 12, 1))
        self.assertEqual(self.s.by_category(1, date(2026, 12, 1)), [("Food", 700)])

    def test_csv_neutralises_formulas(self):
        self.s.add(1, 500, "Food", "=1+1")
        self.assertIn(b"5.00,Food,'=1+1", self.s.export_csv(1))


class HandlerTest(unittest.TestCase):
    def setUp(self):
        bot.store = Store(":memory:")
        self.user = SimpleNamespace(id=1)
        self.data = {}

    def tearDown(self):
        bot.store.db.close()

    def send(self, handler, text):
        msg = SimpleNamespace(text=text, reply_text=AsyncMock(), reply_document=AsyncMock())
        update = SimpleNamespace(message=msg, effective_user=self.user)
        asyncio.run(handler(update, SimpleNamespace(args=text.split()[1:], user_data=self.data)))
        return msg.reply_text.call_args[0][0] if msg.reply_text.called else msg.reply_document

    def press(self, data):
        q = SimpleNamespace(data=data, answer=AsyncMock(), edit_message_text=AsyncMock())
        asyncio.run(bot.button(SimpleNamespace(callback_query=q, effective_user=self.user),
                               SimpleNamespace(user_data=self.data)))
        self.markup = q.edit_message_text.call_args[1].get("reply_markup")
        return q.edit_message_text.call_args[0][0]

    def test_guided_add(self):
        self.assertIn("How much", self.send(bot.on_text, bot.ADD))
        self.assertIn("couldn't read", self.send(bot.on_text, "abc"))
        self.assertIn("What was it for", self.send(bot.on_text, "12.50"))
        self.assertIn("Fun", self.press("cat:1:Fun"))
        self.press("note:1")
        self.assertIn("cinema trip", self.send(bot.on_text, "cinema trip"))
        self.assertEqual(bot.store.get(1, 1), (1250, "Fun", "cinema trip"))
        self.assertIn("Fun: $12.50 (100%)", self.send(bot.summary, "/month@my_bot"))
        self.assertIn("This week: $12.50", self.press("sum:week"))

    def test_quick_add_and_delete(self):
        self.assertIn("Food", self.send(bot.on_text, "12.50 lunch"))
        self.assertIn("Tap one", self.send(bot.on_text, bot.RECENT))
        self.assertIn("Delete this", self.press("askdel:1"))
        self.assertIn("lunch", self.press("open:1"))
        self.assertIn("Deleted", self.press("del:1"))
        self.assertIn("already deleted", self.press("del:1"))
        self.assertIn("No expenses", self.press("recent"))

    def test_budget(self):
        self.assertIn("No monthly budget", self.send(bot.on_text, bot.BUDGET))
        self.assertIn("$500.00", self.press("bud:500"))
        self.press("bud:other")
        self.assertIn("just a number", self.send(bot.on_text, "lots"))
        self.assertIn("$10.00", self.send(bot.on_text, "10"))
        self.assertIn("Over", self.send(bot.on_text, "600 rent"))
        self.assertIn("No monthly budget", self.press("bud:off"))
        self.assertIn("Budget saved", self.send(bot.budget, "/budget 500"))

    def test_menu_and_cancel_end_a_question(self):
        self.send(bot.on_text, bot.ADD)
        self.send(bot.on_text, bot.SUMMARY)
        self.assertEqual(self.data, {})
        self.send(bot.on_text, bot.ADD)
        self.assertEqual(self.press("cancel"), "Cancelled.")
        self.assertEqual(self.data, {})
        self.assertTrue(self.send(bot.on_text, bot.EXPORT).called)

    def test_cannot_touch_other_users_expense(self):
        bot.store.add(2, 500, "Food", "x")
        for data in ("open:1", "cat:1:Fun", "note:1", "del:1"):
            self.assertIn("already deleted", self.press(data))
        self.assertEqual(bot.store.get(2, 1), (500, "Food", "x"))

    def test_every_button_works_and_fits(self):
        self.send(bot.on_text, "5 lunch")
        seen, queue = set(), ["recent", "sum:today", "bud:500"]
        while queue:
            data = queue.pop()
            if data in seen or data.startswith("del:"):
                continue
            seen.add(data)
            self.assertLessEqual(len(data.encode()), 64)  # Telegram's limit
            self.press(data)
            if self.markup:
                queue += [b.callback_data for row in self.markup.inline_keyboard for b in row]
        self.assertGreater(len(seen), 15)

    def test_allowlist(self):
        old, bot.ALLOWED = bot.ALLOWED, {99}
        try:
            with self.assertRaises(ApplicationHandlerStop):
                self.send(bot.guard, "hi")
        finally:
            bot.ALLOWED = old

    def test_app_builds(self):
        bot.build_app("123:fake")


if __name__ == "__main__":
    unittest.main()
