#!/usr/bin/env bash
# Remove spoiler tags from any Telegram message posted by the bot by editing it
# with plain text (omitting parse_mode strips all <tg-spoiler> entities).
#
# Usage:
#   ./deploy/unspoiler.sh [--chat-id CHAT_ID] [--dry-run] <message_id_or_link> [plain_text]
#
# Accepts either:
#   - A numeric Telegram message ID (e.g. 420), using --chat-id or TELEGRAM_CHANNEL_ID
#   - A Telegram message link copied via "Copy Message Link", e.g.:
#       https://t.me/c/<internal_chat_id>/<message_id>
#       https://t.me/c/<internal_chat_id>/<thread_id>/<message_id>
#       https://t.me/c/<internal_chat_id>/<message_id>?thread=<thread_id>
#       https://t.me/<public_username>/<message_id>
#       https://t.me/<public_username>/<thread_id>/<message_id>
#     (Chat ID is derived automatically from the link unless --chat-id is passed.)
#
# If [plain_text] is omitted, reads text from stdin (paste from Telegram
# "Copy Text" then press Ctrl-D, or pipe from clipboard).
#
# Environment variables (e.g. from `set -a && source .env && set +a`):
#   TELEGRAM_CHANNEL_ID  Default chat ID when passing a bare message ID
#   TELEGRAM_BOT_TOKEN   Bot token (if unset, fetched from GCP Secret Manager)
#   PROJECT_ID           GCP project for Secret Manager (optional if gcloud default is set)
#   SECRET_NAME          Secret Manager secret name (default: teledram-bot-token)

set -euo pipefail

usage() {
  cat >&2 <<'EOF'
Usage:
  unspoiler.sh [--chat-id CHAT_ID] [--dry-run] <message_id_or_link> [plain_text]

Examples:
  # Using a Telegram Message Link (auto-detects chat ID and message ID):
  ./deploy/unspoiler.sh "https://t.me/c/1234567890/137/420"

  # Pipe directly from clipboard after Telegram "Copy Text":
  wl-paste | ./deploy/unspoiler.sh "https://t.me/c/1234567890/137/420"
  xclip -o -selection clipboard | ./deploy/unspoiler.sh 420
  pbpaste | ./deploy/unspoiler.sh 420

  # Inline single-line text:
  ./deploy/unspoiler.sh 420 "Selection for day 1: Whisky Name, by Person!"
EOF
  exit 1
}

EXPLICIT_CHAT_ID=""
DRY_RUN="false"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --chat-id)
      [[ $# -ge 2 ]] || usage
      EXPLICIT_CHAT_ID="$2"
      shift 2
      ;;
    --dry-run)
      DRY_RUN="true"
      shift
      ;;
    -h|--help)
      usage
      ;;
    --)
      shift
      break
      ;;
    -*)
      echo "Unknown option: $1" >&2
      usage
      ;;
    *)
      break
      ;;
  esac
done

[[ $# -ge 1 && $# -le 2 ]] || usage
TARGET="$1"

# Strip query string (?single, ?thread=...), fragment, and trailing slash
CLEAN_TARGET="${TARGET%%#*}"
CLEAN_TARGET="${CLEAN_TARGET%%\?*}"
CLEAN_TARGET="${CLEAN_TARGET%/}"

URL_CHAT_ID=""
MSG_ID=""

if [[ "${CLEAN_TARGET}" =~ ^[0-9]+$ ]]; then
  MSG_ID="${CLEAN_TARGET}"
elif [[ "${CLEAN_TARGET}" =~ ^(https?://)?(t\.me|telegram\.me|telegram\.dog)/c/([0-9]+)/([0-9]+)(/([0-9]+))?$ ]]; then
  URL_CHAT_ID="-100${BASH_REMATCH[3]}"
  if [[ -n "${BASH_REMATCH[6]}" ]]; then
    MSG_ID="${BASH_REMATCH[6]}"
  else
    MSG_ID="${BASH_REMATCH[4]}"
  fi
elif [[ "${CLEAN_TARGET}" =~ ^(https?://)?(t\.me|telegram\.me|telegram\.dog)/([A-Za-z][A-Za-z0-9_]{3,})/([0-9]+)(/([0-9]+))?$ ]]; then
  URL_CHAT_ID="@${BASH_REMATCH[3]}"
  if [[ -n "${BASH_REMATCH[6]}" ]]; then
    MSG_ID="${BASH_REMATCH[6]}"
  else
    MSG_ID="${BASH_REMATCH[4]}"
  fi
else
  echo "Error: expected a positive integer message ID or Telegram message link, got '${TARGET}'." >&2
  exit 1
fi

if [[ $((10#${MSG_ID})) -le 0 ]]; then
  echo "Error: message_id must be a positive integer, got '${MSG_ID}'." >&2
  exit 1
fi
MSG_ID="$((10#${MSG_ID}))"

if [[ -n "${EXPLICIT_CHAT_ID}" ]]; then
  CHAT_ID="${EXPLICIT_CHAT_ID}"
elif [[ -n "${URL_CHAT_ID}" ]]; then
  CHAT_ID="${URL_CHAT_ID}"
else
  CHAT_ID="${TELEGRAM_CHANNEL_ID:-}"
fi

if [[ -z "${CHAT_ID}" ]]; then
  echo "Error: pass a Telegram message link, pass --chat-id, or set TELEGRAM_CHANNEL_ID." >&2
  exit 1
fi

if [[ $# -eq 2 ]]; then
  RAW_TEXT="$2"
else
  if [[ -t 0 ]]; then
    echo "Paste the plain message text below, then press Ctrl-D:" >&2
  fi
  RAW_TEXT="$(cat)"
fi

CLEAN_TEXT="$(
  printf '%s' "${RAW_TEXT}" \
    | jq -Rsr 'gsub("\r\n"; "\n") | gsub("\r"; "\n") | sub("^\\s+"; "") | sub("\\s+$"; "")'
)"
if [[ -z "${CLEAN_TEXT}" ]]; then
  echo "Error: message text cannot be empty." >&2
  exit 1
fi

PAYLOAD="$(jq -n \
  --arg chat_id "${CHAT_ID}" \
  --argjson message_id "${MSG_ID}" \
  --arg text "${CLEAN_TEXT}" \
  '{chat_id: $chat_id, message_id: $message_id, text: $text, link_preview_options: {is_disabled: true}}')"

if [[ "${DRY_RUN}" == "true" ]]; then
  echo "${PAYLOAD}"
  exit 0
fi

BOT_TOKEN="${TELEGRAM_BOT_TOKEN:-}"
if [[ -z "${BOT_TOKEN}" ]]; then
  SECRET_NAME="${SECRET_NAME:-teledram-bot-token}"
  GCLOUD_ARGS=(secrets versions access latest --secret="${SECRET_NAME}")
  if [[ -n "${PROJECT_ID:-}" ]]; then
    GCLOUD_ARGS+=(--project="${PROJECT_ID}")
  fi
  BOT_TOKEN="$(gcloud "${GCLOUD_ARGS[@]}")"
fi

RESPONSE="$(
  printf 'url = "https://api.telegram.org/bot%s/editMessageText"\n' "${BOT_TOKEN}" \
    | curl -sS -K - -X POST -H "Content-Type: application/json" --data-binary "${PAYLOAD}"
)"
unset BOT_TOKEN

if [[ "$(printf '%s' "${RESPONSE}" | jq -r '.ok // false')" == "true" ]]; then
  printf '%s\n' "${RESPONSE}" | jq '{ok, message_id: .result.message_id, text: .result.text}'
else
  DESC="$(printf '%s' "${RESPONSE}" | jq -r '.description // "Unknown Telegram API error"')"
  if [[ "${DESC,,}" == *"message is not modified"* ]]; then
    echo "Message ${MSG_ID} is already un-spoilered (unchanged)." >&2
    exit 0
  fi
  echo "Telegram API error: ${DESC}" >&2
  exit 1
fi
