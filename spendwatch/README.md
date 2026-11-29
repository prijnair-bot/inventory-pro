# SpendWatch

A small background agent that watches a household's CommBank and NAB accounts
through Open Banking and keeps both partners up to date in a Telegram group:
what's safe to spend until payday, when a budget runs ahead of plan, how the
house deposit is tracking, and whether any savings are free for gold or other
investments. You can also ask it questions, answered by a low-cost AI model
(Claude Haiku 5.5) from numbers the program has calculated.

It runs every 2 hours on GitHub Actions (free) and needs no server. The only
dependency is the Anthropic SDK, for the optional AI answers.

## What it sends

| When | Message |
|---|---|
| A weekly or monthly budget passes 80% / 100% | `🛒 Groceries: $142 of $175 this week (81%). $33 left for 3 more days.` |
| 3rd, 5th, 7th grocery trip in a week | `🧺 That's grocery trip number 3 this week ($102 so far)…` |
| A single non-bill purchase of $150+ | `💸 Big purchase: $254 at Kmart (Shopping).` |
| Groceries/eating out/shopping on the credit card (after a set date) | `💳 Groceries $45 at Coles went on the credit card…` |
| Any Amex/Afterpay/Zip payment after they're closed | `⚠️ $42 to Afterpay. Amex/Afterpay/Zip were meant to be closed.` |
| Monday and Thursday 8am | `🟢 Safe to spend until Thu 10 Dec: $310 (about $103 a day)` with the bills, savings and buffer already set aside, and what's left in each budget |
| Wednesday 6pm | Midweek check of the weekly budgets |
| Sunday 7pm | Weekly summary: budgets, grocery trips, biggest casual spends, savings, house fund, plus one AI suggestion |
| 15th of the month, 7pm | Monthly review: savings pots, what's free to invest (split by your rules, e.g. gold / ETF), gold price and holdings |
| 28th of the month | Savings this month against the target |
| Dates you set | Reminders (e.g. "Zip interest-free amount expires Monday") |

Spending during a trip you list in the config counts against the trip budget,
so a holiday doesn't set off the weekly alerts.

## Ask the bot

In the Telegram group (or a private chat with the bot):

| Command | Answer |
|---|---|
| `/safe` | Safe to spend until the next payday |
| `/budget` | What's left in each budget, and savings this month |
| `/invest` | Savings pots and what's free to invest |
| `/gold` | Gold price, and the value of what you hold |
| `/bills` | Bills in the next 14 days |
| `/trips` | Trip money |
| `/ask can we afford a $200 dinner on Saturday?` | An AI answer from your numbers |

In a private chat any message is treated as a question. For now the bot checks
for messages every 2 hours, so answers come at the next run; moving it to a
webhook (e.g. Firebase) will make them instant.

## How savings are split

1. **Emergency fund** (`[pots] emergency_fund`): kept in cash.
2. **Trips**: bookings still to pay plus spending money for trips not yet finished.
3. **House deposit** (`[savings] house_goal`): the rest, until the goal is reached.

**Free to invest** is only money beyond all three, plus anything saved above the
monthly target in a month when the house fund is on schedule. While the deposit
is behind schedule the answer is $0, with how far behind it is. These are
numbers from your own rules, not financial advice.

## The AI part

- Model: `claude-haiku-5-5` (set in `[ai]`). At this volume it costs well under
  $1 a month. Set a monthly spend limit on the API key in the Anthropic Console.
- The program calculates every number. The model gets a snapshot of those numbers
  (budgets, safe to spend, bills, pots, gold, trips) and only words the reply; it is
  told not to calculate or invent figures. See it with `python -m spendwatch facts`.
- The snapshot holds totals and shop names, never account numbers or names.
- Without an API key everything still works; `/ask` and the weekly tip are skipped.

## Privacy

This repository is public, so nothing personal is committed:

- Your real config (names, account numbers, budgets, local shop names) lives in
  the `SPENDWATCH_CONFIG` **repository secret**, or a git-ignored `config.toml` locally.
- Keys and tokens are repository secrets.
- The workflow log prints only counts ("212 transactions checked, 1 message sent").
- The saved state holds hashed alert keys, the Telegram message position and the
  public gold price: no balances, purchases or names.
- Bank access is read-only through the Consumer Data Right; no bank password is
  stored anywhere. You can withdraw consent at any time in your bank's app.

Making the repository private is still a good idea (Settings → General → Danger
zone → Change visibility).

## Setup (about 30 minutes, once)

### 1. Telegram

1. In Telegram, message **@BotFather**, send `/newbot`, pick a name. Copy the **bot token**.
2. Create a group with your partner and add the bot to it. Send any message in the group.
3. On a computer with Python 3.11+:
   ```sh
   cd spendwatch
   TELEGRAM_BOT_TOKEN=<token> python -m spendwatch telegram-setup
   ```
   Copy the group's chat id (it starts with `-`).
4. Test: `TELEGRAM_BOT_TOKEN=<token> TELEGRAM_CHAT_ID=<id> python -m spendwatch telegram-test`

### 2. Open Banking (Basiq)

1. Sign up at [basiq.io](https://basiq.io), create an application, and copy its **API key**.
   Check the current pricing on their site; connections for a household are a few dollars a month.
2. Create your Basiq user and get the consent link:
   ```sh
   BASIQ_API_KEY=<key> python -m spendwatch basiq-connect --email you@example.com
   ```
   It prints `BASIQ_USER_ID=…` (keep it) and a link.
3. Open the link on your phone, choose **CommBank**, and approve sharing in the CommBank app.
   Run `basiq-connect` again (it reuses the user id from `BASIQ_USER_ID`) and connect **NAB** the same way.
   Joint accounts can be shared by either of you; a personal account must be shared by its owner.

### 3. Your config

```sh
cp config.example.toml config.toml   # then edit: accounts, budgets, rules, trips, reminders
```

Check it against your bank exports before going live:

```sh
python -m spendwatch report --csv commbank.csv:joint_everyday --csv nab.csv:nab_grocery --show-other
python -m spendwatch backtest --csv commbank.csv:joint_everyday --csv nab.csv:nab_grocery --start 2026-10-01 --end 2026-10-31
python -m spendwatch run --dry-run        # live Open Banking data, printed instead of sent
python -m spendwatch ask /safe            # try any bot command or question
python -m spendwatch facts                # the numbers the bot and AI work from
```

With CSV files, pass balances to try safe-to-spend and pots offline:
`--balance joint_everyday=1200 --balance saver=72000 --now 2026-12-07T08:30`.

`report` shows monthly averages per category and lists anything uncategorised, so
you can add your local shops under `[rules]`. `backtest` replays the history
and prints every alert that would have fired.

### 4. GitHub secrets and schedule

In the repository: **Settings → Secrets and variables → Actions → New repository secret**:

| Secret | Value |
|---|---|
| `SPENDWATCH_CONFIG` | the whole contents of your `config.toml` |
| `TELEGRAM_BOT_TOKEN` | from BotFather |
| `TELEGRAM_CHAT_ID` | the group id |
| `BASIQ_API_KEY` | from the Basiq dashboard |
| `BASIQ_USER_ID` | printed by `basiq-connect` |
| `ANTHROPIC_API_KEY` | from console.anthropic.com (optional: enables `/ask` and tips) |
| `TELEGRAM_ALLOWED_USERS` | optional: your Telegram user ids, comma-separated, to allow private chats with the bot |

The workflow in `.github/workflows/spendwatch.yml` must be on the **default branch** for the
schedule to run. Trigger it once by hand (Actions → SpendWatch → Run workflow): the first
run sends a "connected" message with the current status and then alerts start.

To change a budget later, edit the `SPENDWATCH_CONFIG` secret; the next run picks it up.

## Development

```sh
python -m unittest discover -s tests -v
```

Code layout:

- `sources/` (Basiq, CSV) → `categorize.py` (rules)
- `recurring.py` (pay days, bills) and `money.py` (safe to spend, pots, free to invest)
- `engine.py` (which alerts are due) and `texts.py` (message wording)
- `facts.py` (the snapshot), `ai.py` (Claude), `bot.py` (Telegram commands)
- `prices.py` (gold price), `notify.py` (Telegram), `state.py` (what was sent)

`bot.handle()` takes one message and returns the reply, so a webhook (such as a
Firebase Cloud Function) can call it directly.
