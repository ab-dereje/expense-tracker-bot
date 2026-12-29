# Expense tracker Telegram bot

Send `/start` for a button menu: add expenses step by step, see summaries, edit or delete
recent expenses, set a monthly budget and export to CSV. You can also just send `12.50 lunch`.

## Setup

1. In Telegram, message **@BotFather**, send `/newbot` and copy the token.
2. Install and configure:

   ```sh
   python3 -m venv .venv
   .venv/bin/pip install -r requirements.txt
   cp .env.example .env    # then paste the token after BOT_TOKEN=
   ```

3. Run: `.venv/bin/python bot.py`

To keep the bot private, send it `/start`, copy your user ID into `ALLOWED_USERS` in `.env`, and restart.

## Notes

- Data is in `expenses.db`. Back up that file.
- Days follow the clock of the machine running the bot; weeks start on Monday.
- The bot replies only while the program is running.
- Edit `CATEGORIES` in `expenses.py` to change categories and their keywords.
- Tests: `.venv/bin/python -m unittest discover tests`
# expense-tracker-bot
