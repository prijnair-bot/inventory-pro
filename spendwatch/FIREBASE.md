# Running SpendWatch on Firebase

What you end up with:

| Piece | What it does |
|---|---|
| `check_spending` function | Runs every hour from 6:17am to 10:17pm (Sydney). Reads the statements you've uploaded (or Open Banking) and sends the alerts that are due. |
| `telegram` function | Telegram sends every message in your group to it, and the bot replies within seconds. CSV statements sent to the group are saved and checked straight away. |
| Firestore | Remembers which alerts were already sent, and holds the transactions from your uploads. |
| Secret Manager (5 secrets) | Your config and keys. Nothing personal is in the code. |

Everything runs in Google's Sydney region (`australia-southeast1`).

**Cost:** Firebase needs the pay-as-you-go **Blaze** plan, but at this volume it should
stay inside the free allowance ($0). Separately: Claude Haiku 5.5 under $1 a month, and
Basiq about $5 a month only if you use Open Banking instead of the weekly upload.

**Weekly upload or Open Banking?** With `source = "upload"` in `config.toml` (see
[Weekly upload](#weekly-upload) below) you send CSV statements to the bot once a week and
don't need Basiq: skip steps 1.2 and 3.7, and set the `BASIQ_API_KEY` secret to `none`.

Allow about an hour the first time. Do the parts in order.

---

## Part 1: Get your keys (about 20 minutes)

Keep everything you collect here in a password manager, never in chat or email.

### 1.1 Telegram bot
1. In Telegram, open **@BotFather** → `/newbot` → give it a name (e.g. *Home Money Bot*) and a
   username ending in `bot`. Copy the **bot token** (looks like `123456:ABC-...`).
2. Still in @BotFather, send `/setprivacy`, pick the bot and choose **Disable**. Otherwise the
   bot can't see the CSV files you send to the group.
3. Create a Telegram **group** with your wife and add the bot to it. Send "hi" in the group.
   (If the bot was already in the group before you turned privacy off, remove it and add it again.)
4. You'll find the group's **chat id** in Part 3 (step 3.6).
5. Optional, to also chat with the bot privately: message **@userinfobot** from each of your
   phones to get your **user ids**.

### 1.2 Open Banking (Basiq): skip this if you use the weekly upload
1. Sign up at **dashboard.basiq.io**, create an application, and copy its **API key**.
   Check the current price on their site.
2. You'll connect the banks in Part 3 (step 3.7), once the code is on your computer.

### 1.3 Anthropic (the AI)
1. Sign up at **console.anthropic.com** → *API keys* → create a key and copy it.
2. In *Billing* / *Limits*, set a **monthly spend limit of $5** as a safety cap.
3. Prefer no AI for now? You'll set this secret to `none` instead.

### 1.4 Webhook password
Make up a long random password that Telegram will send with every message, so only Telegram
can talk to your function. Letters, numbers, `-` and `_` only, e.g. from
`python -c "import secrets; print(secrets.token_urlsafe(32))"`.

---

## Part 2: Create the Firebase project (about 10 minutes)

1. Go to **console.firebase.google.com** → **Create a project** → name it, e.g. `spendwatch-home`.
   Google Analytics isn't needed; turn it off.
2. Bottom left: **Upgrade** → **Blaze** → add your card.
3. Set a budget alert: in the Google Cloud console go to **Billing → Budgets & alerts →
   Create budget**, amount **$1**, alerts at 50% / 100%.
   A budget alert emails you; it doesn't stop charges.
4. **Build → Firestore Database → Create database**:
   - **Standard edition**, if it asks.
   - Location **australia-southeast1 (Sydney)**. This can't be changed later.
   - Start in **production mode**.

---

## Part 3: Set up your computer (about 20 minutes)

Install, if you don't have them:
- **Node.js LTS** from nodejs.org (for the Firebase command-line tool)
- **Python 3.12** from python.org (Windows: tick *Add python.exe to PATH*)
- **Git** from git-scm.com

Then open a terminal (Windows: **PowerShell**; Mac: **Terminal**):

```sh
# 3.1 Firebase command-line tool
npm install -g firebase-tools
firebase login

# 3.2 Get the code
git clone https://github.com/prijnair-bot/inventory-pro.git
cd inventory-pro
git checkout claude/personal-finance-spending-alerts-3uwale   # or `main` once merged

# 3.3 Link this folder to your Firebase project
firebase use --add          # pick spendwatch-home, alias: default
```

```sh
# 3.4 Python environment, inside the spendwatch folder. Firebase looks for it at spendwatch/venv
cd spendwatch

# Mac / Linux:
python3.12 -m venv venv
source venv/bin/activate

# Windows PowerShell:
py -3.12 -m venv venv
venv\Scripts\activate

pip install -r requirements.txt
```

**3.5 Your settings.** Save the `config.toml` I sent you into the `spendwatch` folder.
It's git-ignored, so it never gets uploaded to GitHub.

**3.6 Telegram chat id.** Put the bot token in the terminal session first:

```sh
# Mac / Linux:
export TELEGRAM_BOT_TOKEN="123456:ABC-..."
# Windows PowerShell:
$env:TELEGRAM_BOT_TOKEN="123456:ABC-..."

python -m spendwatch telegram-setup     # shows your group's id (starts with -)
```

**3.7 Connect your banks** (Open Banking only; with the weekly upload, skip to 3.8 and
instead load your first statements with
`python -m spendwatch import-csv CSVData.csv --account joint`, once per account). Put the Basiq API key in the terminal session the same way
(`BASIQ_API_KEY`), then run:

```sh
python -m spendwatch basiq-connect --email you@example.com
```

This prints `BASIQ_USER_ID=...`; note the id.
1. Open the link it prints on your phone and connect **CommBank**. You approve the sharing
   inside the CommBank app.
2. Set `BASIQ_USER_ID` in the terminal, run `basiq-connect` again, and connect **NAB**.
3. To include a personal (not joint) account, its owner does the same with their own login.

Then check which accounts came through:

```sh
python -m spendwatch basiq-accounts
```

Make sure each account's last digits match the `match = "..."` lines in `config.toml`.

**3.8 Plain settings.** Copy `.env.example` to `.env` (in the `spendwatch` folder) and fill in:

```
TELEGRAM_CHAT_ID=-100xxxxxxxxxx      # from step 3.6
TELEGRAM_ALLOWED_USERS=              # optional: your user ids from step 1.1, comma-separated
BASIQ_USER_ID=xxxxxxxx               # from step 3.7 (leave empty with the weekly upload)
```

**3.9 Try it on your computer first.** Nothing is sent; messages are printed:

```sh
python -m spendwatch run --dry-run
python -m spendwatch ask /safe
```

---

## Part 4: Store the secrets in Firebase (5 minutes)

Still in the `spendwatch` folder, run each command and paste the value when it asks:

```sh
firebase functions:secrets:set SPENDWATCH_CONFIG --data-file config.toml
firebase functions:secrets:set TELEGRAM_BOT_TOKEN
firebase functions:secrets:set TELEGRAM_WEBHOOK_SECRET      # the password from 1.4
firebase functions:secrets:set BASIQ_API_KEY               # weekly upload: type none
firebase functions:secrets:set ANTHROPIC_API_KEY            # or type: none
```

The first time, it asks to turn on **Secret Manager**; say yes.

---

## Part 5: Deploy (10 minutes the first time)

From the **repository root** (`cd ..` back to `inventory-pro`):

```sh
firebase deploy --only functions,firestore:rules
```

- The first deploy switches on several Google services (Cloud Functions, Cloud Build,
  Artifact Registry, Cloud Scheduler, Cloud Run). That can take 5–10 minutes.
- If it asks about an **Artifact Registry cleanup policy**, answer **yes**, with **1 day**.
  This deletes old copies of the code so storage stays free.
- At the end it prints the **telegram function's URL**, for example
  `https://telegram-abc123-ts.a.run.app`. Copy it.

---

## Part 6: Point Telegram at Firebase (2 minutes)

```sh
cd spendwatch
# set TELEGRAM_BOT_TOKEN and TELEGRAM_WEBHOOK_SECRET in the terminal (like step 3.6), then:
python -m spendwatch telegram-webhook --url https://telegram-abc123-ts.a.run.app
```

It should print `Webhook set.` and the URL.

---

## Part 7: Check it works

1. In the Telegram group, send `/help`. The bot should reply within a few seconds.
   Then try `/safe` and `/ask how are we going on groceries this week?`
   With the weekly upload, send a CSV statement with the caption `joint`: the bot replies
   with the number of new transactions and what's left in each budget.
2. Trigger the hourly check by hand:
   - In the Google Cloud console go to **Cloud Scheduler**.
   - Find the job for `check_spending` and choose **Force run**.
   - You should get the "SpendWatch is connected" message. After that, alerts arrive on their own.
3. Logs: `firebase functions:log`, or **Functions → Logs** in the Firebase console. They show
   counts only, never amounts.

### If something is wrong

| What you see | What to do |
|---|---|
| The bot doesn't reply | Run `python -m spendwatch telegram-webhook` (no URL). It shows the last error Telegram got. |
| Last error mentions `403` | The webhook password in Firebase and in your terminal differ. Set both again, then redeploy. |
| Deploy says `venv` not found | Create the venv inside `spendwatch` (step 3.4). |
| Deploy says the plan doesn't allow it | The project isn't on Blaze yet (Part 2). |
| A `Basiq ... failed: HTTP 403` error in the logs | The bank consent expired or the API key changed. Run `basiq-connect` again. |
| The bot ignores CSV files in the group | Privacy mode is still on: @BotFather → `/setprivacy` → Disable, then remove the bot from the group and add it again. |
| "I couldn't tell which account that file is from" | Send it again with a caption: `joint`, `nab` or `card` (the `aliases` in `config.toml`). |

---

## Weekly upload

Set `source = "upload"` under `[general]` in `config.toml` and give each account you'll
send weekly some `aliases` (see `config.example.toml`). Then, once a week (Sunday is easiest),
export and send **three files**:

#### Exporting the CSV files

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

#### Sending them to the bot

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

The transactions are stored in Firestore: collection `spendwatch_txns`, one document per
account per month (`joint_everyday_2026-12`), and `spendwatch/balances` with the latest
balance and the last upload per account. The security rules keep everyone else out.

---

## Changing things later

- **A budget, bill or rule:**
  1. Edit `config.toml`.
  2. Run `firebase functions:secrets:set SPENDWATCH_CONFIG --data-file config.toml`.
  3. Run `firebase deploy --only functions`. Functions only pick up a new secret version on deploy.
- **New code from GitHub:** run `git pull`, then `firebase deploy --only functions`.
- **Pause everything:** in Cloud Scheduler choose **Pause** on the job. To stop the bot
  replying, run `python -m spendwatch telegram-webhook --delete`.

## How it fits together

- `main.py` holds the two Firebase functions. They call `spendwatch/service.py`, the same
  code the command line uses.
- **State:** Firestore document `spendwatch/alerts` holds the list of alerts already sent.
  The security rules (`firestore.rules`) block all other access.
- **Plain settings:** chat ids and the Basiq user id come from `.env`.
- **Secrets:** your config, the bot token, the webhook password, the Basiq API key and the
  Anthropic API key come from Secret Manager.
- **Open Banking refresh:** Basiq is asked to fetch fresh bank data at most every 3 hours.
  The questions you ask the bot use the latest data it already holds.
