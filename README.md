# TeleDram

Deterministic December whisky advent bot for Telegram, deployed on **Google Cloud Run Jobs + Cloud Scheduler** (`europe-west2`).

Each day from **December 1 through December 24 at 21:00 `Europe/London`**, TeleDram:

1. Reads the day's whisky selection and selector from a Google Sheet (respecting the `Show?` posting gate).
2. Posts the reveal message to a Telegram channel with spoiler tags:
   > Today's selection was: ||$SELECTION, by $PERSON||!
3. Immediately follows with a deterministic, non-repeating whisky fact from [World Whisky Day's 100 Whisky Facts](https://www.worldwhiskyday.com/100-whisky-facts/) (fresh deterministic shuffle each December; zero database required).

No AI, no always-on server, no exported Google Service Account JSON keys, and no hardcoded spreadsheet IDs in the repository.

---

## Google Sheet Schema

Both the **`Day Test`** (test) and **`Day`** (prod) tabs use header-matched columns:

| `Show?` | `Day` | `Selection` | `Person` |
| :--- | :--- | :--- | :--- |
| `yes` | `1` | `Test Whiskey Day 1` | `Zoë` |
| `yes` | `2` | `Test Whiskey Day 2` | `Mango` |

- **`Show?` posting gate:** Only rows with `Show?` set to `yes` (or `true`/`y`/`1`) are posted. Any other value (e.g., `no` or blank) logs a clean skip and exits `0`.

---

## 1. Set Up the Telegram Bot & Channel

1. Message **[@BotFather](https://t.me/BotFather)** on Telegram and send `/newbot`.
2. Name: `TeleDram`, username: e.g. `TeleDramWhiskyBot`. Copy the HTTP API token.
3. Open your Telegram channel → **Administrators** → **Add Administrator** → select your bot.
4. Grant **only** the **Post Messages** permission.
5. Get your channel or supergroup ID (`TELEGRAM_CHANNEL_ID`):
   - **Public channel:** `@your_channel_username`
   - **Private channel or supergroup:** post a temporary message (or `/ping@YourBotUsername` in a group/topic), run:
     ```bash
     curl -s "https://api.telegram.org/bot<YOUR_BOT_TOKEN>/getUpdates" \
       | jq '.result[] | (.channel_post // .message) | {chat_id: .chat.id, thread_id: .message_thread_id, title: .chat.title}'
     ```
     and copy the numeric `chat_id` (starts with `-100...`). If your supergroup has **Topics** enabled, also copy `thread_id` (`message_thread_id`) for `TELEGRAM_THREAD_ID` / `TELEGRAM_TEST_THREAD_ID`.

---

## 2. Deploy to GCP Cloud Run Jobs

```bash
chmod +x deploy/setup-gcp.sh

PROJECT_ID="your-gcp-project-id" \
GOOGLE_SHEET_ID="your-google-sheet-id" \
TELEGRAM_CHANNEL_ID="-1001234567890" \
TELEGRAM_BOT_TOKEN="123456789:your-bot-token" \
./deploy/setup-gcp.sh
```

*(Optionally pass `TELEGRAM_TEST_CHANNEL_ID="-100..."` for a separate test chat, and/or `TELEGRAM_THREAD_ID` / `TELEGRAM_TEST_THREAD_ID` when posting to specific Topics inside a supergroup.)*

### Grant Google Sheet Access (Zero Key Files)

In your Google Sheet, click **Share** and grant **Viewer** (read-only) access to the runtime Service Account printed by `setup-gcp.sh`:

```text
teledram-runner@<PROJECT_ID>.iam.gserviceaccount.com
```

---

## 3. Test Mode & Switching Between Test and Prod

### Run a live on-demand test for any day (e.g., 12 Dec)

`--update-env-vars` on `gcloud run jobs execute` applies **only to that single execution** and does not alter the permanent scheduled job:

```bash
gcloud run jobs execute teledram \
  --region europe-west2 \
  --update-env-vars "TELEDRAM_ENV=test,TELEDRAM_TEST_DATE=12 Dec" \
  --wait
```

You can also trigger this in the GCP Console under **Cloud Run → Jobs → `teledram` → Execute with overrides → Environment variables** (`TELEDRAM_ENV=test`, `TELEDRAM_TEST_DATE=12 Dec`).

Supported `TELEDRAM_TEST_DATE` formats: `12 Dec`, `Dec 12`, `2026-12-12`, or `12`.

### Switch between Test (`"Day Test"`) and Prod (`"Day"`)

```bash
# Promote to production ("Day" tab) — instant config update, no rebuild needed
gcloud run jobs update teledram \
  --region europe-west2 \
  --update-env-vars "TELEDRAM_ENV=prod"

# Switch back to test ("Day Test" tab)
gcloud run jobs update teledram \
  --region europe-west2 \
  --update-env-vars "TELEDRAM_ENV=test"
```

---

## 4. Local Development & Testing

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# Run unit tests & linter
pytest
ruff check src tests

# Local dry-run against your Google Sheet (requires gcloud ADC login with Sheets scope)
gcloud auth application-default login \
  --scopes="https://www.googleapis.com/auth/spreadsheets.readonly,https://www.googleapis.com/auth/cloud-platform"

teledram --env test --sheet-id "<YOUR_GOOGLE_SHEET_ID>" --test-date "12 Dec" --dry-run
teledram --env test --sheet-id "<YOUR_GOOGLE_SHEET_ID>" --all-days --dry-run
```

---

## License

Licensed under the **GNU General Public License v3.0** — see [LICENSE](LICENSE) for details.
