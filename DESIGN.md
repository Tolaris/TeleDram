# TeleDram — System Design Document (As-Built)

**Status:** Implemented & Verified — synced with [Tolaris/TeleDram](https://github.com/Tolaris/TeleDram) (`8eb4c99`)  
**License:** GNU General Public License v3.0 (`LICENSE`)  
**Deployment Target:** Google Cloud Platform (Cloud Run Jobs + Cloud Scheduler, `europe-west2`)  
**Target Schedule:** December 1–25, 21:00 `Europe/London` (Dec 1–24 advent reveals + Dec 25 final un-spoiler & Christmas farewell)

---

## 1. Overview & Architecture

**TeleDram** is a lightweight, fully deterministic, stateless batch job (no AI, no database, no always-on server). Each evening from December 1 through December 24 at `21:00 Europe/London`, **Cloud Scheduler** triggers a **Cloud Run Job** that:

1. Resolves the target date in `Europe/London` (verifying Dec 1–25 unless overridden via `TELEDRAM_TEST_DATE`).
2. Reads the active tab (`"Day Test"` in `test`, `"Day"` in `prod`) of the Google Sheet via the Google Sheets API v4 using the Cloud Run Job's attached GCP Service Account (zero exported JSON key files; `GOOGLE_SHEET_ID` is always injected at runtime and never committed to Git).
3. Looks up today's row and checks the **`Show?` posting gate** (exits `0` cleanly without posting if disabled).
4. On days 2–24, queries Cloud Logging for the preceding day's spoilered main-topic messages (selection reveal and optional tasting notes) and edits them via `editMessageText` to remove their spoilers before posting today's messages.
5. Posts **Message 1** (the spoiler-wrapped whisky reveal), optional **Message 2** (spoiler-wrapped tasting notes), and **Message 3** (deterministic whisky fact) to the target Telegram broadcast channel or supergroup (and optional Forum **Topic** via `message_thread_id`).
6. Optionally un-spoilers the preceding day's compact log entry and posts today's compact daily log entry to a dedicated log channel/topic (`prod` runs only unless a test log target is explicitly configured).
7. On **December 25**, removes all remaining spoilers from December 24's messages (reveal, tasting notes, and compact log) and posts `"Merry Christmas, friends! We've ta'en a cup o' kindness yet — twenty-four of them, in fact. The last spoilers are lifted and the advent calendar is complete. Here's to guid company, fine whisky, and auld lang syne — see you next December!"` to the main topic.
8. Emits structured JSON logs to Cloud Logging, exits `0`, and scales immediately back to zero.

```mermaid
flowchart LR
    CS["Cloud Scheduler (0 21 1-25 12 * Europe/London)"] -->|"OAuth trigger (run.invoker)"| CRJ["Cloud Run Job (TeleDram Container)"]
    SM["Secret Manager (teledram-bot-token)"] -->|"Mounted env var"| CRJ
    CRJ -->|"ADC + spreadsheets.readonly"| GS["Google Sheets API (Day Test / Day tab)"]
    CRJ -->|"importlib.resources"| FD["Bundled 100 Whisky Facts (facts.json)"]
    CRJ -->|"POST /sendMessage (Reveal + Fact)"| TG["Telegram Bot API"]
    CRJ -.->|"Optional POST /sendMessage (Compact Log)"| TG
    TG --> CH["Telegram Channel / Supergroup Topic"]
    TG -.-> LOG["Optional Daily Log Channel / Topic"]
```

### Why Cloud Run Jobs (instead of a Cloud Run Service)?

| Aspect | Cloud Run Job (Implemented) | Cloud Run Service |
| :--- | :--- | :--- |
| **Execution model** | Run-to-completion script; exits immediately | Must run an HTTP server listening on `$PORT` |
| **Attack surface** | No public HTTP endpoint exposed | Exposes an HTTPS URL (must lock down ingress/IAM) |
| **Manual testing / overrides** | One-liner: `gcloud run jobs execute teledram --update-env-vars ...` | Requires crafting authenticated HTTP requests |
| **Cost** | Effectively \$0/month (within GCP Always Free tier) | Effectively \$0/month |

---

## 2. Language, Runtime & Dependencies

- **Language:** **Python 3.12** (non-root container built on `python:3.12-slim`; `Dockerfile` copies `pyproject.toml`, `README.md`, `LICENSE`, and `src/`).
- **Frameworks:** **None.** TeleDram is outbound-only and does not receive Telegram updates or serve HTTP, avoiding the overhead of `python-telegram-bot`, `aiogram`, `FastAPI`, or `Flask`.
- **Runtime Dependencies (`pyproject.toml`):**
  - `httpx>=0.27.0,<1.0.0` — HTTP client with explicit timeouts and targeted retry handling for both Telegram Bot API and Google Sheets API v4.
  - `google-auth>=2.35.0,<3.0.0` + `requests>=2.32.0,<3.0.0` — obtains short-lived OAuth2 tokens scoped to `https://www.googleapis.com/auth/spreadsheets.readonly` via Cloud Run Application Default Credentials (or local service account impersonation).
  - Python standard library (`zoneinfo`, `hashlib`, `html`, `json`, `argparse`, `importlib.resources`).
- **Dev Dependencies:** `pytest`, `ruff` (**68 unit tests** passing, 0 lint issues).

---

## 3. Core Behavior & Deterministic Logic

### 3.1 Daily Execution Sequence

```mermaid
sequenceDiagram
    participant CS as Cloud Scheduler
    participant TD as TeleDram (Cloud Run Job)
    participant GS as Google Sheets API
    participant TG as Telegram Bot API

    CS->>TD: Trigger execution at 21:00 Europe/London
    TD->>TD: Resolve target date (Europe/London or TELEDRAM_TEST_DATE)
    TD->>GS: GET /v4/spreadsheets/{ID}/values/'{TAB}'!A:Z
    GS-->>TD: Rows (Show?, Day, Selection, Person)
    TD->>TD: Check Show? gate & validate (selection, person)
    TD->>TD: Compute deterministic fact for (year, day)
    TD->>TG: POST /sendMessage (Message 1: HTML spoiler reveal + optional thread_id)
    TG-->>TD: 200 OK (message_1_id)
    TD->>TG: POST /sendMessage (Message 2: whisky fact + optional thread_id)
    TG-->>TD: 200 OK (message_2_id)
    opt Compact log target configured for active env
        TD->>TG: POST /sendMessage (Message 3: Day N spoiler log -> log chat/topic)
        TG-->>TD: 200 OK (log_message_id)
    end
    TD->>TD: Log structured JSON summary and exit 0
```

### 3.2 Google Sheet Reading, Environment Switching & Posting Gate

- **Spreadsheet ID:** Always passed at runtime via required `GOOGLE_SHEET_ID` env var (or `--sheet-id` CLI flag)—never committed anywhere in code, tests, scripts, or docs. Validated against `^[A-Za-z0-9_-]+$` in both `config.py` and `sheets.py` to prevent URL path traversal or query injection.
- **Environment Mode (`TELEDRAM_ENV`, default `test`) & Routing:**

  | Setting | `TELEDRAM_ENV=test` | `TELEDRAM_ENV=prod` |
  | :--- | :--- | :--- |
  | **Default Sheet Tab** | `Day Test` (overridable via `GOOGLE_SHEET_TAB`) | `Day` (overridable via `GOOGLE_SHEET_TAB`) |
  | **Target Chat** | `TELEGRAM_TEST_CHANNEL_ID` if set, else `TELEGRAM_CHANNEL_ID` | `TELEGRAM_CHANNEL_ID` |
  | **Target Topic (`message_thread_id`)** | `TELEGRAM_TEST_THREAD_ID` if set; falls back to `TELEGRAM_THREAD_ID` **only** when sharing the same chat | `TELEGRAM_THREAD_ID` (optional) |
  | **Compact Log Target** | `TELEGRAM_TEST_LOG_CHANNEL_ID` / `TELEGRAM_TEST_LOG_THREAD_ID` only (**never** writes to prod log) | `TELEGRAM_LOG_CHANNEL_ID` (defaults to `TELEGRAM_CHANNEL_ID`) / `TELEGRAM_LOG_THREAD_ID` |

- **Confirmed Sheet Schema (`Day Test` and `Day` tabs):**

  | `Show?` | `Day` | `Selection` | `Person` |
  | :--- | :--- | :--- | :--- |
  | `yes` | `1` | `Test Whiskey Day 1` | `Zoë` |
  | `yes` | `2` | `Test Whiskey Day 2` | `Mango` |

- **Header-based Parsing & Validation:**
  - Columns matched case-insensitively (`Show?`/`Show`, `Day`, `Selection`, `Person`), ignoring extra notes columns.
  - `Day` matches `1`–`24` (and tolerates `Day 1`, `1 Dec`, `Dec 1`, `YYYY-12-DD`); duplicate day rows fail loudly with `SheetError`.
  - **`Show?` posting gate:** Truthy values (`yes`, `y`, `true`, `1`, case-insensitive) enable posting; any other value (`no`, `false`, blank) logs `"skipped": true, "reason": "show_flag_disabled"` and exits `0` without calling Telegram. If a tab omits the `Show?` column, rows default to shown.
  - **Unicode & completeness:** Preserves full UTF-8 (`Zoë`, accents, etc.) and fails loudly if a shown row has an empty `Selection` or `Person`.

### 3.3 Message Formatting, Forum Topics & Compact Daily Log

1. **Message 1 — Daily Reveal (`parse_mode="HTML"`):**
   ```html
   Selection for day {day}: <tg-spoiler>{html.escape(selection, quote=False)}, by {html.escape(person, quote=False)}</tg-spoiler>!
   ```
   Using `<tg-spoiler>` with `parse_mode="HTML"` renders identically to `||...||` across all Telegram clients while avoiding `MarkdownV2`'s 18-character escaping pitfalls (hyphens, parentheses, decimals, apostrophes, exclamation marks in whisky names). `quote=False` preserves clean apostrophes/quotes.

2. **Message 2 — Optional Tasting Notes (`parse_mode="HTML"`):**
   When the optional `Tasting Notes` column (column E) is populated for that day, sent immediately after Message 1 in the same non-log `chat_id` (and `message_thread_id` if configured):
   ```html
   Tasting notes:
   <tg-spoiler>{html.escape(tasting_notes, quote=False)}</tg-spoiler>
   ```

3. **Message 3 — Whisky Fact (plain text):**
   Sent immediately after Tasting Notes (or Message 1 if no tasting notes are present) to the same `chat_id` (and `message_thread_id` if configured), formatted as `Fun fact: {fact_text}` with `link_preview_options={"is_disabled": True}`.

4. **Previous-Day Un-spoilering (Optional, `TELEDRAM_REMOVE_SPOILERS`, default `false`) & Compact Daily Log (`parse_mode="HTML"`):**
   When `TELEDRAM_REMOVE_SPOILERS=true` (or `--remove-spoilers`), on days 2–25 TeleDram queries Google Cloud Logging (`entries:list`, via `roles/logging.viewer`) for the most recent earlier December day's spoilered message IDs — both in the main topic (`Posted whisky selection message.` and optional `Posted whisky tasting notes message.`) and, when configured (`TELEGRAM_LOG_THREAD_ID` / `TELEGRAM_LOG_CHANNEL_ID` in `prod`, or `TELEGRAM_TEST_LOG_*` in `test`), in the log topic (`Posted whisky log message.`). It edits each found message via Telegram `editMessageText` to remove its spoiler tag:
   - Reveal: `Selection for day {prev_day}: {selection}, by {person}!`
   - Tasting notes (if posted): `Tasting notes:\n{tasting_notes}`
   - Compact log (if configured): `Day {prev_day}: {selection}, by {person}`

   When `TELEDRAM_REMOVE_SPOILERS=false` (default), previous spoilers are left untouched and Cloud Logging is not queried during posting runs. (Explicit manual `--unspoiler-day N` / `TELEDRAM_UNSPOILER_DAY=N` runs always perform their requested un-spoilering.) If no prior entry is found or an edit fails, it logs a clean skip/warning and continues. On days 1–24 when the log topic is configured, it then posts today's spoiler-protected log line:
   ```html
   Day {day}: <tg-spoiler>{html.escape(selection, quote=False)}, by {html.escape(person, quote=False)}</tg-spoiler>
   ```
   `test` runs are strictly isolated and never write to (or edit) production topics.

5. **December 25 — Optional Final Un-spoiler & Christmas Farewell:**
   On December 25, TeleDram removes all remaining spoilers from December 24's messages (if `TELEDRAM_REMOVE_SPOILERS=true`) and posts the plain-text farewell to the main topic:
   ```text
   Merry Christmas, friends! We've ta'en a cup o' kindness yet — twenty-four of them, in fact. The last spoilers are lifted and the advent calendar is complete. Here's to guid company, fine whisky, and auld lang syne — see you next December!
   ```

### 3.4 Bundled 100 Whisky Facts & Deterministic Non-Repeating Selection

- **Bundled static dataset (`src/teledram/data/facts.json`):** All 100 cleaned, unique facts from `https://www.worldwhiskyday.com/100-whisky-facts/`, loaded via `importlib.resources` (zero runtime dependency on the third-party site).
- **Fresh deterministic yearly shuffle (`facts.py`):**
  - For a given `(year, day)`, permute `[0, ..., 99]` by sorting each index `i` on `SHA-256(f"{FACT_SEED}:year-{year}:{i}")` and choose `order[day - 1]`.
  - Guarantees **24 unique facts per December**, a **fresh pseudo-random order every December**, **zero database state**, and **identical results across Python versions and CPUs**.

### 3.5 Security Hardening

- **Secret Redaction:** `Config.bot_token` uses `field(repr=False)` and `TelegramClient.__repr__` omits credentials. Both `TelegramClient._redact` and top-level `main._redact_secrets` scrub raw and URL-encoded bot tokens from any exception or unexpected error log; `sheets._redact_token` scrubs OAuth2 Bearer tokens; wrapped exceptions use `from None` to avoid leaking raw tracebacks containing secrets.
- **Input Validation:** Strict regex validation on `GOOGLE_SHEET_ID` (`^[A-Za-z0-9_-]+$`), positive-integer validation on all `*_THREAD_ID` values, strict `Dec 1`–`Dec 25` range validation on `TELEDRAM_TEST_DATE`, and newline rejection in `deploy/setup-gcp.sh` YAML quoting.
- **Safe Secret Handling in Deployment & Setup:** `deploy/setup-gcp.sh` writes non-secret env vars to a temporary `chmod 600` YAML file (`--env-vars-file`, cleaned up via `trap EXIT`) rather than passing values on the command line, skips adding duplicate Secret Manager versions unless `ROTATE_SECRET=true`, and `README.md` uses `read -rsp` + `curl -K -` (stdin) and `chmod 600 .env` so tokens never hit shell history or `ps`.

---

## 4. Repository Structure

```text
TeleDram/
├── .dockerignore                  # Excludes .env, .git, .github, tests, deploy, caches (keeps README.md & LICENSE for pip)
├── .env.example                   # Documented env var template (no real IDs or secrets)
├── .github/
│   └── workflows/
│       └── deploy.yml             # CI (ruff + pytest) & keyless CD to Cloud Run Jobs via GCP WIF on main
├── .gitignore                     # Ignores .env*, key files, .venv, caches
├── Dockerfile                     # Non-root python:3.12-slim image; copies pyproject.toml, README.md, LICENSE, src/
├── LICENSE                        # GNU General Public License v3.0
├── README.md                      # Operator setup, Topics discovery, .env deploy, dry-run & local impersonation guide
├── pyproject.toml                 # Minimal deps (google-auth, httpx, requests), CLI entrypoint `teledram`, ruff/pytest config
├── deploy/
│   ├── setup-gcp.sh               # Idempotent GCP provisioning & deploy script (YAML env file, ROTATE_SECRET guard)
│   └── setup-github-deploy.sh     # One-time keyless GitHub Actions WIF & least-privilege deployer SA setup
├── src/
│   └── teledram/
│       ├── __init__.py
│       ├── config.py              # Env/CLI loading, test/prod routing, Topics & log targets, date & sheet-ID validation
│       ├── data/
│       │   ├── __init__.py
│       │   └── facts.json         # Verified 100 whisky facts from World Whisky Day
│       ├── facts.py               # SHA-256 deterministic yearly fact selector
│       ├── sheets.py              # Google Sheets API v4 client (ADC scoped), header parser, Bearer redaction
│       ├── telegram.py            # Outbound Telegram API client (HTML spoilers, Topics, compact log, retries, redaction)
│       └── main.py                # CLI & Cloud Run Job entrypoint, Cloud Logging JSON, top-level secret redaction
└── tests/                         # 68 unit tests (pytest)
    ├── test_config.py
    ├── test_facts.py
    ├── test_main.py
    ├── test_sheets.py
    └── test_telegram.py
```

---

## 5. Setup Guides

### 5.1 Creating the Telegram Bot & Connecting a Channel or Supergroup Topic

1. Message **[@BotFather](https://t.me/BotFather)** on Telegram, send `/newbot`, name it `TeleDram`, and copy the HTTP API token.
2. Add the bot to your target chat:
   - **Broadcast channel:** Channel Info → **Administrators** → **Add Administrator** → select bot → grant **only** **Post Messages**.
   - **Group / supergroup (including Forum Topics):** Add the bot as a regular member (admin permissions are unnecessary unless posting is restricted).
3. Discover `TELEGRAM_CHANNEL_ID` (and optional `TELEGRAM_THREAD_ID` / `TELEGRAM_TEST_THREAD_ID` / `TELEGRAM_LOG_THREAD_ID`):
   - **Public channel:** `@your_channel_username`.
   - **Private channel or supergroup / Topics:** Post a temporary message in the channel—or `/ping@YourBotUsername` inside the target group/topic (required when Group Privacy Mode is enabled)—then query `getUpdates` via stdin so the token is not exposed in shell history or `ps`:
     ```bash
     read -rsp "Telegram bot token: " TELEGRAM_BOT_TOKEN; echo
     printf 'url = "https://api.telegram.org/bot%s/getUpdates"\n' "$TELEGRAM_BOT_TOKEN" \
       | curl -s -K - \
       | jq '.result[] | (.channel_post // .message) | select(. != null) | {chat_id: .chat.id, thread_id: .message_thread_id, topic: .reply_to_message.forum_topic_created.name, title: .chat.title}'
     unset TELEGRAM_BOT_TOKEN
     ```

### 5.2 Granting Google Sheet Access (Zero Key Files)

1. `deploy/setup-gcp.sh` enables `sheets.googleapis.com` and creates the dedicated runtime Service Account:
   `teledram-runner@<PROJECT_ID>.iam.gserviceaccount.com`.
2. In Google Sheets, click **Share**, add `teledram-runner@<PROJECT_ID>.iam.gserviceaccount.com` as **Viewer** (uncheck **Notify people**), and click **Share**.
3. On Cloud Run, `google.auth.default(scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"])` fetches short-lived OAuth2 tokens directly from the metadata server—zero `.json` key files ever created.
4. **Local development auth:** Use **Service Account Impersonation** (`roles/iam.serviceAccountTokenCreator` + `gcloud auth application-default login --impersonate-service-account=teledram-runner@<PROJECT_ID>.iam.gserviceaccount.com`) so local dry-runs use the exact same identity as Cloud Run without hitting blocked default-client Sheets OAuth scopes. *(Remove the `serviceAccountTokenCreator` binding in shared projects after local testing.)*

---

## 6. GCP Deployment & Operations

### 6.1 GCP Resources Provisioned (`europe-west2`)

| Resource | Name | Purpose |
| :--- | :--- | :--- |
| **APIs Enabled** | `run`, `cloudscheduler`, `secretmanager`, `sheets`, `cloudbuild`, `artifactregistry` | Core serverless & Sheets stack |
| **Runtime Service Account** | `teledram-runner@<PROJECT>.iam.gserviceaccount.com` | Attached to Cloud Run Job; `roles/secretmanager.secretAccessor` on `teledram-bot-token` + Viewer on Sheet |
| **Scheduler Service Account** | `teledram-scheduler@<PROJECT>.iam.gserviceaccount.com` | Used by Cloud Scheduler; `roles/run.invoker` on `teledram` Cloud Run Job only |
| **Secret Manager Secret** | `teledram-bot-token` | Stores `TELEGRAM_BOT_TOKEN` (new versions added only when `ROTATE_SECRET=true`) |
| **Cloud Run Job** | `teledram` (`europe-west2`, 512 MiB RAM, 1 vCPU, `--max-retries 0`, `--task-timeout 60s`) | Executes one daily posting run and exits |
| **Cloud Scheduler Job** | `teledram-daily` (`0 21 1-25 12 *`, `Europe/London`, `--max-retry-attempts 0`) | Triggers the Cloud Run Job API nightly Dec 1–25 |

### 6.2 Deploying with `.env` + `deploy/setup-gcp.sh`

```bash
cp .env.example .env
chmod 600 .env
# Populate PROJECT_ID, GOOGLE_SHEET_ID, TELEGRAM_CHANNEL_ID, TELEGRAM_BOT_TOKEN,
# and optional TELEGRAM_TEST_*, TELEGRAM_*_THREAD_ID, TELEGRAM_LOG_* variables

set -a && source .env && set +a
./deploy/setup-gcp.sh
```

> [!NOTE]
> `deploy/setup-gcp.sh` deploys using `--env-vars-file` (replacing all non-secret env vars on the job with the values from your current environment). Keep `TELEDRAM_ENV=prod` in `.env` (or pass `TELEDRAM_ENV=prod ./deploy/setup-gcp.sh`) on subsequent redeploys once promoted to production.
>
> For ongoing code deployments, run `./deploy/setup-github-deploy.sh` once to configure **GCP Workload Identity Federation** (`teledram-deployer` with `roles/artifactregistry.writer` on `cloud-run-source-deploy`, `roles/run.developer` on the `teledram` job, and `roles/iam.serviceAccountUser` on `teledram-runner`, restricted to `Tolaris/TeleDram` on `refs/heads/main`). Thereafter, `.github/workflows/deploy.yml` runs `ruff` + `pytest` and executes `gcloud run jobs update teledram --image ...` on every push to `main` without altering live env vars or Secret Manager bindings.

### 6.3 Test Mode, Dry Runs, Promotion & Logs

- **Live on-demand Test Mode (single execution; does not modify permanent job config):**
  ```bash
  gcloud run jobs execute teledram \
    --region europe-west2 \
    --update-env-vars "TELEDRAM_ENV=test,TELEDRAM_TEST_DATE=12 Dec" \
    --wait
  ```
- **Cloud Run Dry Run against production data (logs messages without posting to Telegram):**
  ```bash
  gcloud run jobs execute teledram \
    --region europe-west2 \
    --update-env-vars "TELEDRAM_ENV=prod,TELEDRAM_DRY_RUN=true,TELEDRAM_TEST_DATE=1 Dec" \
    --wait
  ```
- **Switch between Test (`Day Test`) and Prod (`Day`) without rebuilding:**
  ```bash
  gcloud run jobs update teledram --region europe-west2 --update-env-vars "TELEDRAM_ENV=prod"
  gcloud run jobs update teledram --region europe-west2 --update-env-vars "TELEDRAM_ENV=test"
  ```
- **Inspect structured Cloud Logging output:**
  ```bash
  gcloud logging read \
    'resource.type="cloud_run_job" AND resource.labels.job_name="teledram"' \
    --limit=10 --format="value(jsonPayload)"
  ```
- **No double-posting:** Both Cloud Run Job (`--max-retries 0`) and Cloud Scheduler (`--max-retry-attempts 0`) disable automatic whole-job retries so a partial failure (e.g., Message 1 sent, Message 2 or 3 failed) never re-posts Message 1. Transient network/429/5xx errors *before* Telegram accepts a request are retried inside `TelegramClient` (up to 3 attempts, honoring `retry_after`).

---

## 7. As-Built Summary

- **Repository:** Public GNU GPLv3 repository at [Tolaris/TeleDram](https://github.com/Tolaris/TeleDram) with zero hardcoded spreadsheet IDs or secrets ✅
- **Deployment:** GCP Cloud Run Jobs + Cloud Scheduler in `europe-west2` via idempotent `deploy/setup-gcp.sh` ✅
- **Language & Stack:** Python 3.12 (`httpx`, `google-auth`, `requests`), no framework, 68 passing unit tests + clean `ruff` ✅
- **Telegram Delivery:** Broadcast channels and supergroup **Topics** (`message_thread_id`), HTML `<tg-spoiler>` reveal, deterministic yearly-shuffled whisky fact, plus optional prod-isolated compact daily log (`Day N: ||selection, by person||`) ✅
- **Google Sheets:** Header-based `Show?` (posting gate), `Day`, `Selection`, `Person`; zero-key ADC auth on Cloud Run and Service Account Impersonation locally ✅
- **Test vs. Prod & Test Mode:** Instant `TELEDRAM_ENV=test` (`Day Test`) ↔ `prod` (`Day`) switching, single-execution `TELEDRAM_TEST_DATE` simulation, and Cloud Run / local `--dry-run` ✅
