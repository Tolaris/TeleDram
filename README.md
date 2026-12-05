# TeleDram

Deterministic December whisky advent bot for Telegram, deployed on **Google Cloud Run Jobs + Cloud Scheduler** (`europe-west2`).

Each day from **December 1 through December 24 at 21:00 `Europe/London`**, TeleDram:

1. Reads the day's whisky selection, selector, and optional tasting notes from a Google Sheet (respecting the `Show?` posting gate).
2. When `TELEDRAM_REMOVE_SPOILERS=true` (default: `false`), looks up the preceding day's spoilered messages in Cloud Logging and edits them to remove their spoiler tags (reveal, tasting notes, and compact log entry). When `false`, previous spoilers are left untouched.
3. Posts today's reveal message to a Telegram channel or supergroup (optionally a specific **Topic**) with spoiler tags:
   > Selection for day $NUMBER: ||$SELECTION, by $PERSON||!
4. If `Tasting Notes` is populated for that day, sends a second message in the same chat/Topic with spoiler tags:
   > Tasting notes:  
   > ||$TASTING_NOTES||
5. Immediately follows with a deterministic, non-repeating whisky fact from [World Whisky Day's 100 Whisky Facts](https://www.worldwhiskyday.com/100-whisky-facts/) (fresh deterministic shuffle each December; zero database required):
   > Fun fact: $FACT
6. Optionally posts a compact log line to a dedicated log channel or Topic (prod runs only by default):
   > Day 1: ||$SELECTION, by $PERSON|| *(edited the next day to `Day 1: $SELECTION, by $PERSON` when `TELEDRAM_REMOVE_SPOILERS=true`)*

On **December 25 at 21:00 `Europe/London`**, TeleDram runs one final time (removing December 24's remaining spoilers if `TELEDRAM_REMOVE_SPOILERS=true`) and posts:
> Merry Christmas, friends! We've ta'en a cup o' kindness yet — twenty-four of them, in fact. The last spoilers are lifted and the advent calendar is complete. Here's to guid company, fine whisky, and auld lang syne — see you next December!

No AI, no always-on server, no exported Google Service Account JSON keys, and no hardcoded spreadsheet IDs in the repository.

---

## Google Sheet Schema

Both the **`Day Test`** (test) and **`Day`** (prod) tabs use header-matched columns:

| `Show?` | `Day` | `Selection` | `Person` | `Tasting Notes` *(optional)* |
| :--- | :--- | :--- | :--- | :--- |
| `yes` | `1` | `Test Whiskey Day 1` | `Zoë` | `Colour: ...` / `Nose: ...` / `Palate: ...` / `Finish: ...` |
| `yes` | `2` | `Test Whiskey Day 2` | `Mango` | `Colour: ...` / `Nose: ...` / `Palate: ...` / `Finish: ...` |

- **`Show?` posting gate:** Only rows with `Show?` set to `yes` (or `true`/`y`/`1`) are posted. Any other value (e.g., `no` or blank) logs a clean skip and exits `0`.

---

## 1. Set Up the Telegram Bot & Chat

1. Message **[@BotFather](https://t.me/BotFather)** on Telegram and send `/newbot`.
2. Name: `TeleDram`, username: e.g. `TeleDramWhiskyBot`. Copy the HTTP API token.
3. Add the bot to your target chat:
   - **Broadcast channel:** Open the channel → **Administrators** → **Add Administrator** → select your bot and grant **only** the **Post Messages** permission.
   - **Group / supergroup (including Topics):** Add the bot as a regular member (admin permissions are not needed unless posting is restricted).
4. Get your chat ID (`TELEGRAM_CHANNEL_ID`) and, if using **Topics**, your topic ID (`TELEGRAM_THREAD_ID` / `TELEGRAM_TEST_THREAD_ID`):
   - **Public channel:** `@your_channel_username`
   - **Private channel or supergroup:** post a temporary message in the channel — or `/ping@YourBotUsername` inside the group or specific topic (required when Group Privacy Mode is on) — then run (using stdin so the token is not saved in shell history or visible in `ps`):
     ```bash
     read -rsp "Telegram bot token: " TELEGRAM_BOT_TOKEN; echo
     printf 'url = "https://api.telegram.org/bot%s/getUpdates"\n' "$TELEGRAM_BOT_TOKEN" \
       | curl -s -K - \
       | jq '.result[] | (.channel_post // .message) | select(. != null) | {chat_id: .chat.id, thread_id: .message_thread_id, topic: .reply_to_message.forum_topic_created.name, title: .chat.title}'
     unset TELEGRAM_BOT_TOKEN
     ```
     Copy the numeric `chat_id` (starts with `-100...`). If your supergroup has **Topics** enabled, also copy `thread_id` (`message_thread_id`) for `TELEGRAM_THREAD_ID` (prod topic) and/or `TELEGRAM_TEST_THREAD_ID` (test topic).

---

## 2. Deploy to GCP Cloud Run Jobs

Load variables from a local `.env` file (copied from `.env.example`, ignored by `.gitignore` and `.dockerignore`) so `TELEGRAM_BOT_TOKEN` is never recorded in shell history:

```bash
cp .env.example .env
chmod 600 .env
# Edit .env with your PROJECT_ID, GOOGLE_SHEET_ID, TELEGRAM_CHANNEL_ID, and TELEGRAM_BOT_TOKEN

chmod +x deploy/setup-gcp.sh
set -a && source .env && set +a
./deploy/setup-gcp.sh
```

`deploy/setup-gcp.sh` deploys in `TELEDRAM_ENV=test` by default (on the first deploy, accept the prompt to create the `cloud-run-source-deploy` Artifact Registry repo). Re-running the script is idempotent and skips adding duplicate Secret Manager versions; pass `ROTATE_SECRET=true` when intentionally rotating `TELEGRAM_BOT_TOKEN`.

*(Optionally set `TELEGRAM_TEST_CHANNEL_ID` for a separate test chat, and/or `TELEGRAM_THREAD_ID` / `TELEGRAM_TEST_THREAD_ID` when posting to specific Topics inside a supergroup. In `test` mode, `TELEGRAM_TEST_THREAD_ID` is used if set; otherwise it falls back to `TELEGRAM_THREAD_ID` when sharing the same chat. Set `TELEGRAM_LOG_THREAD_ID` (and optionally `TELEGRAM_LOG_CHANNEL_ID`) to also post a compact `Day N: ||$SELECTION, by $PERSON||` log entry on `prod` runs; `test` runs never write to the prod log unless `TELEGRAM_TEST_LOG_THREAD_ID` / `TELEGRAM_TEST_LOG_CHANNEL_ID` is explicitly set.)*

### Grant Google Sheet Access (Zero Key Files)

In your Google Sheet, click **Share** and grant **Viewer** (read-only) access to the runtime Service Account printed by `setup-gcp.sh` (uncheck **Notify people**):

```text
teledram-runner@<PROJECT_ID>.iam.gserviceaccount.com
```

### Automatic Deploys from GitHub Actions (Keyless WIF)

Once initial provisioning with `./deploy/setup-gcp.sh` is complete, every push to `main` can automatically run `ruff` + `pytest`, build and push a new container image, and update the Cloud Run Job image via [`.github/workflows/deploy.yml`](.github/workflows/deploy.yml) — without modifying your live environment variables or Secret Manager bindings, and with **zero exported GCP JSON keys**.

Run the one-time Workload Identity Federation setup script locally (or in Cloud Shell):

```bash
chmod +x deploy/setup-github-deploy.sh
set -a && source .env && set +a
./deploy/setup-github-deploy.sh
```

This creates a least-privilege `teledram-deployer` service account restricted via OIDC to `Tolaris/TeleDram` on `main`, and configures the three GitHub Actions secrets (`GCP_PROJECT_ID`, `GCP_WORKLOAD_IDENTITY_PROVIDER`, `GCP_DEPLOY_SERVICE_ACCOUNT`, stored as Secrets so they are masked in public Actions logs). You can also trigger a manual deploy at any time via **Actions → Test & Deploy to Cloud Run → Run workflow** (or `gh workflow run deploy.yml`).

---

## 3. Test Mode, Dry Runs & Switching Between Test and Prod

### Run a live on-demand test for any day (e.g., 12 Dec)

`--update-env-vars` on `gcloud run jobs execute` applies **only to that single execution** and does not alter the permanent scheduled job:

```bash
gcloud run jobs execute teledram \
  --region europe-west2 \
  --update-env-vars "TELEDRAM_ENV=test,TELEDRAM_TEST_DATE=12 Dec" \
  --wait
```

You can also run a single-day **dry run** (reads the sheet and logs formatted output without sending anything to Telegram):

```bash
gcloud run jobs execute teledram \
  --region europe-west2 \
  --update-env-vars "TELEDRAM_ENV=prod,TELEDRAM_DRY_RUN=true,TELEDRAM_TEST_DATE=1 Dec" \
  --wait
```

To inspect structured JSON logs from recent Cloud Run executions:

```bash
gcloud logging read \
  'resource.type="cloud_run_job" AND resource.labels.job_name="teledram"' \
  --limit=10 --format="value(jsonPayload)"
```

You can also trigger ad-hoc runs in the GCP Console under **Cloud Run → Jobs → `teledram` → Execute with overrides → Environment variables** (`TELEDRAM_ENV=test`, `TELEDRAM_TEST_DATE=12 Dec`).

Supported `TELEDRAM_TEST_DATE` formats: `12 Dec`, `Dec 12`, `2026-12-12`, or `12` (Dec 1–25).

### Manually Un-spoiler a Specific Day or Arbitrary Message

To remove spoilers from all messages posted for a specific December day (`1`–`24`) without posting any new messages (reads text from the sheet and looks up message IDs in Cloud Logging):

```bash
# On Cloud Run Jobs (prod Day 1):
gcloud run jobs execute teledram \
  --region europe-west2 \
  --update-env-vars "TELEDRAM_ENV=prod,TELEDRAM_UNSPOILER_DAY=1" \
  --wait

# Or locally via the CLI (add --dry-run to preview first):
teledram --env prod --unspoiler-day 1
```

To remove spoilers from **any arbitrary bot message** using either its Telegram **Message Link** (`Copy Message Link`) or numeric **Message ID** (paste plain text from `Copy Text`, or pass it as the second argument):

```bash
./deploy/unspoiler.sh "https://t.me/c/<internal_chat_id>/<thread_id>/<message_id>"
# or with a bare message ID (uses TELEGRAM_CHANNEL_ID or --chat-id):
./deploy/unspoiler.sh --chat-id -1001234567890 420 "Plain replacement text"
```

### Switch between Test (`"Day Test"`) and Prod (`"Day"`)

Switching `TELEDRAM_ENV` updates both the Google Sheet tab (`Day Test` ↔ `Day`) and the target test/prod chat & topic without rebuilding the container:

```bash
# Promote to production ("Day" tab + TELEGRAM_CHANNEL_ID / TELEGRAM_THREAD_ID)
gcloud run jobs update teledram \
  --region europe-west2 \
  --update-env-vars "TELEDRAM_ENV=prod"

# Switch back to test ("Day Test" tab + TELEGRAM_TEST_CHANNEL_ID / TELEGRAM_TEST_THREAD_ID)
gcloud run jobs update teledram \
  --region europe-west2 \
  --update-env-vars "TELEDRAM_ENV=test"
```

---

## 4. Local Development & Testing

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"   # installs the `teledram` CLI into .venv/bin/

# Run unit tests & linter
pytest
ruff check src tests

# Local dry-run against your Google Sheet via teledram-runner service account impersonation
# (zero key files, avoids blocked default-client Sheets OAuth scopes, matches Cloud Run identity)
gcloud services enable iamcredentials.googleapis.com
gcloud iam service-accounts add-iam-policy-binding \
  "teledram-runner@<YOUR_GCP_PROJECT_ID>.iam.gserviceaccount.com" \
  --member="user:$(gcloud config get-value account)" \
  --role="roles/iam.serviceAccountTokenCreator"

gcloud auth application-default login \
  --impersonate-service-account="teledram-runner@<YOUR_GCP_PROJECT_ID>.iam.gserviceaccount.com"

# (Wait ~60s on first IAM grant for propagation)
teledram --env test --sheet-id "<YOUR_GOOGLE_SHEET_ID>" --test-date "12 Dec" --dry-run
teledram --env test --sheet-id "<YOUR_GOOGLE_SHEET_ID>" --all-days --dry-run
```

*(Note: `roles/iam.serviceAccountTokenCreator` on `teledram-runner` also allows minting tokens that can access `teledram-bot-token` in Secret Manager. In a shared GCP project, remove this IAM binding when you finish local testing.)*

---

## License

Licensed under the **GNU General Public License v3.0** — see [LICENSE](LICENSE) for details.
