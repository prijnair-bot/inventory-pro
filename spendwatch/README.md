# SpendWatch

A small background agent that watches a household's CommBank and NAB accounts
(from the CSV statements you send it each week, or through Open Banking) and keeps
both partners up to date in a Telegram group:
what's safe to spend until payday, when a budget runs ahead of plan, how the
house deposit is tracking, and whether any savings are free for gold or other
investments. You can also ask it questions, answered by a low-cost AI model
(Claude Haiku 5.5) from numbers the program has calculated.

It runs on **Firebase** (two Cloud Functions in Sydney, inside the free allowance of the
Blaze plan): an hourly check that sends alerts, and a Telegram webhook so the bot answers
within seconds. **Setup guide: [FIREBASE.md](FIREBASE.md).** It can also run from any
computer with `python -m spendwatch run` and `poll`.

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

In a private chat any message is treated as a question. On Firebase the bot
answers within seconds.

## Weekly upload

Open Banking isn't always available, so SpendWatch can work from bank statements
instead: once a week, export a CSV from NetBank and NAB internet banking and send it to
the Telegram group. Turn it on in `config.toml`:

```toml
[general]
source = "upload"        # "basiq" = Open Banking

[accounts.joint_everyday]
label = "Joint everyday"
aliases = ["joint", "commbank"]   # words that identify this account's uploads
```

### Exporting the CSV files

Export the last 7–14 days each time. Overlapping dates are fine: transactions already
saved are skipped. The first time, export about two months so budgets and savings have
history to work from.

**CommBank NetBank** (computer browser, netbank.com.au):
1. Log on and open the account (e.g. the joint everyday account, or the credit card).
2. Above the transaction list, choose **Export** (the download icon).
3. Pick the date range, choose **CSV**, and export. The file is usually called `CSVData.csv`.

**NAB internet banking** (computer browser, nab.com.au):
1. Log in and open the account, then **Transaction history**.
2. Set the date range, choose **Export** → **CSV**, and download.
   The NAB file includes the account number, so the bot recognises it without a caption.

The banks move these buttons around from time to time; look for "Export" or "Download"
next to the transaction list. The CommBank app's own CSV (with a "Transaction Date"
header) works too.

### Sending them to the bot

Drop each file into the Telegram group and type a caption on it:

| Account | Caption |
|---|---|
| CommBank joint everyday | `joint` |
| NAB joint (groceries) | `nab` (optional: the account number in the file is enough) |
| CommBank credit card | `card` |

The captions are the `aliases` in `config.toml`; any alias or account key works, in any
case (`saver` for the savings account, for example). Without a caption the bot tries the
file name, the NAB account number, then the transactions it already holds; if it still
can't tell, it asks you to send the file again with a caption.

The bot replies with what was new and what's left in each budget:

```
✅ CommBank joint everyday: 47 new transactions (2–8 Dec), balance $1,234.
• Groceries: $25 left this week
• Eating out & takeaway: $62 left this week
```

It then runs the usual checks straight away, so a budget alert fires as soon as the
statement shows it. The balance comes from the newest row of the export (credit card
exports have no balance column). If an account with aliases hasn't been sent for a week,
the bot reminds you on **Sunday after 3pm**: `📥 Time for this week's statements: joint, NAB, card.`

Only the household's chat (and the people in `TELEGRAM_ALLOWED_USERS`) can upload; files
from anyone else are ignored. Telegram groups hide files from bots unless the bot's
**privacy mode is off**: in @BotFather send `/setprivacy`, pick the bot, choose **Disable**,
then remove the bot from the group and add it again.

**On the command line**, load files into a local store (`.state/txns.json`, git-ignored),
for testing or to backfill history:

```sh
python -m spendwatch import-csv CSVData.csv --account joint
python -m spendwatch import-csv nab-export.csv          # account worked out from the file
python -m spendwatch ask /safe                          # reads the same store
```

On Firebase the transactions are kept in Firestore: one document per account per
month in `spendwatch_txns`, and the latest balances in `spendwatch/balances`.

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
  the `SPENDWATCH_CONFIG` **Firebase secret**, or a git-ignored `config.toml` locally.
- Keys and tokens are repository secrets.
- Logs print only counts ("212 transactions checked, 1 message sent",
  "csv upload, 52 rows, 47 new").
- The saved alert state holds hashed alert keys, the Telegram message position and the
  public gold price: no balances, purchases or names.
- With weekly uploads, the transactions and balances from your statements are kept in
  your own Firestore database (or `.state/txns.json` locally). The security rules block
  all access except the functions themselves.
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

Skip this step with the [weekly upload](#weekly-upload) (`source = "upload"`).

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

### 4. Deploy

Follow [FIREBASE.md](FIREBASE.md): store the config and keys as Firebase secrets, deploy
the two functions, and point Telegram at the webhook. GitHub Actions now only runs the tests.

## Development

```sh
python -m unittest discover -s tests -v
```

Code layout:

- `sources/` (Basiq, CSV, `store.py` for uploaded statements) → `categorize.py` (rules)
- `recurring.py` (pay days, bills) and `money.py` (safe to spend, pots, free to invest)
- `engine.py` (which alerts are due) and `texts.py` (message wording)
- `facts.py` (the snapshot), `ai.py` (Claude), `bot.py` (Telegram commands)
- `prices.py` (gold price), `notify.py` (Telegram), `state.py` (what was sent)

- `service.py` (the two jobs: run the checks, answer a message), used by both the
  command line and `main.py` (the Firebase functions)
