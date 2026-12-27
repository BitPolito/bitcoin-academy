#!/usr/bin/env bash
# seed_demo.sh — Populate a fresh BitPolito Academy instance with demo content.
#
# Usage:
#   ./scripts/seed_demo.sh [API_URL] [EMAIL] [PASSWORD]
#
# Defaults:
#   API_URL=http://localhost:8000
#   EMAIL=demo@bitpolito.it
#   PASSWORD=BitPolitoAdmin2024! on this computer. For any other API_URL the script asks for it.
#
# The script:
#   1. Registers (or logs in) the account that owns the course
#   2. Creates a "Bitcoin Standard — Demo" course
#   3. Uploads the Bitcoin whitepaper PDF (downloads it if not present)
#   4. Polls until the document reaches 'ready' status (max 10 min)
#   5. Runs the course builder: outline generation → content generation → publish,
#      so the demo opens on a course with real AI-authored chapters and lessons,
#      not just an indexed document.
#
# Requires: curl, jq

set -euo pipefail

API="${1:-http://localhost:8000}"
EMAIL="${2:-demo@bitpolito.it}"
PASSWORD="${3:-}"
WHITEPAPER_URL="https://bitcoin.org/bitcoin.pdf"
WHITEPAPER_FILE="/tmp/bitcoin_whitepaper.pdf"
MAX_POLL_SECONDS=600
POLL_INTERVAL=5

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

log()   { echo -e "${GREEN}[seed]${NC} $*"; }
warn()  { echo -e "${YELLOW}[warn]${NC} $*"; }
error() { echo -e "${RED}[error]${NC} $*" >&2; }

require() {
  command -v "$1" >/dev/null 2>&1 || { error "Required tool '$1' not found. Install it and retry."; exit 1; }
}

require curl
require jq

if [[ -z "$PASSWORD" ]]; then
  if [[ "$API" =~ ^https?://(localhost|127\.0\.0\.1)(:[0-9]+)?/?$ ]]; then
    PASSWORD='BitPolitoAdmin2024!'
  else
    read -rsp "Password for $EMAIL on $API: " PASSWORD || true
    echo
    [[ -n "$PASSWORD" ]] || { error "A password is needed outside this computer."; exit 1; }
  fi
fi

# ── 1. Authenticate ──────────────────────────────────────────────────────────

log "Attempting registration of $EMAIL …"
REG=$(curl -s -o /dev/null -w "%{http_code}" \
  -X POST "$API/api/auth/register" \
  -H "Content-Type: application/json" \
  -d "$(jq -n --arg email "$EMAIL" --arg password "$PASSWORD" '{$email, $password, display_name: "Demo Teacher"}')")

if [[ "$REG" == "201" ]]; then
  log "Account created."
elif [[ "$REG" == "409" ]]; then
  warn "Account already exists — logging in."
else
  warn "Registration returned HTTP $REG — attempting login."
fi

log "Logging in as $EMAIL …"
LOGIN_RESP=$(curl -s -X POST "$API/api/auth/login" \
  -H "Content-Type: application/json" \
  -d "$(jq -n --arg email "$EMAIL" --arg password "$PASSWORD" '{$email, $password}')")

TOKEN=$(echo "$LOGIN_RESP" | jq -r '.tokens.access_token // empty')
if [[ -z "$TOKEN" ]]; then
  error "Login failed: $(echo "$LOGIN_RESP" | jq -r '.error.message // "unexpected answer"')"
  exit 1
fi
log "Authenticated. Token obtained."

AUTH="-H \"Authorization: Bearer $TOKEN\""

call() {
  local method="$1"; shift
  local path="$1"; shift
  curl -s -X "$method" "$API$path" \
    -H "Authorization: Bearer $TOKEN" \
    "$@"
}

# ── 2. Create demo course ────────────────────────────────────────────────────

log "Creating demo course …"
COURSE_RESP=$(call POST /api/courses \
  -H "Content-Type: application/json" \
  -d '{"title":"Bitcoin Standard — Demo","description":"Corso demo basato sul whitepaper di Satoshi Nakamoto (dominio pubblico)."}')

COURSE_ID=$(echo "$COURSE_RESP" | jq -r '.id // empty')
if [[ -z "$COURSE_ID" ]]; then
  # Course may already exist — list and pick first one with matching title
  warn "Could not create course (may already exist). Looking for existing …"
  COURSE_ID=$(call GET "/api/courses?limit=100" | jq -r '.items[] | select(.title == "Bitcoin Standard — Demo") | .id' | head -1)
fi

if [[ -z "$COURSE_ID" ]]; then
  error "Failed to create or find demo course. Response: $COURSE_RESP"
  exit 1
fi
log "Course ID: $COURSE_ID"

# ── 3. Download whitepaper ───────────────────────────────────────────────────

if [[ ! -f "$WHITEPAPER_FILE" ]]; then
  log "Downloading Bitcoin whitepaper …"
  curl -sL "$WHITEPAPER_URL" -o "$WHITEPAPER_FILE"
  log "Downloaded to $WHITEPAPER_FILE ($(du -sh "$WHITEPAPER_FILE" | cut -f1))."
else
  log "Using cached whitepaper at $WHITEPAPER_FILE."
fi

# ── 4. Upload document ───────────────────────────────────────────────────────

log "Uploading whitepaper to course $COURSE_ID …"
UPLOAD_RESP=$(call POST "/api/courses/$COURSE_ID/documents" \
  -F "file=@$WHITEPAPER_FILE;type=application/pdf")

DOC_ID=$(echo "$UPLOAD_RESP" | jq -r '.id // empty')
if [[ -z "$DOC_ID" ]]; then
  error "Upload failed. Response: $UPLOAD_RESP"
  exit 1
fi
log "Document ID: $DOC_ID — waiting for ingestion …"

# ── 5. Poll until ready ──────────────────────────────────────────────────────

ELAPSED=0
while [[ $ELAPSED -lt $MAX_POLL_SECONDS ]]; do
  STATUS_RESP=$(call GET "/api/documents/$DOC_ID/status")
  DOC_STATUS=$(echo "$STATUS_RESP" | jq -r '.status // "unknown"' 2>/dev/null || echo "unknown")

  if [[ "$DOC_STATUS" == "ready" ]]; then
    log "Document ingested and indexed successfully."
    break
  elif [[ "$DOC_STATUS" == "error" ]]; then
    error "Document ingestion failed. Check service logs."
    exit 1
  fi

  printf "\r${YELLOW}[seed]${NC} Status: %-12s  elapsed: %ds …" "$DOC_STATUS" "$ELAPSED"
  sleep $POLL_INTERVAL
  ELAPSED=$((ELAPSED + POLL_INTERVAL))
done

if [[ $ELAPSED -ge $MAX_POLL_SECONDS ]]; then
  warn "Timed out waiting for ingestion. The document may still be processing."
  warn "Skipping course builder — re-run this script once ingestion completes."
  exit 1
fi

# ── 6. Poll a GenerationRun until it reaches done/error ──────────────────────

poll_run() {
  local run_id="$1"
  local label="$2"
  local elapsed=0
  while [[ $elapsed -lt $MAX_POLL_SECONDS ]]; do
    local run_resp
    run_resp=$(call GET "/api/generation-runs/$run_id")
    local run_status
    run_status=$(echo "$run_resp" | jq -r '.status // "unknown"')
    local run_stage
    run_stage=$(echo "$run_resp" | jq -r '.stage // "-"')

    if [[ "$run_status" == "done" ]]; then
      echo ""
      log "$label complete."
      return 0
    elif [[ "$run_status" == "error" ]]; then
      echo ""
      error "$label failed: $(echo "$run_resp" | jq -r '.error_message // "unknown error"')"
      return 1
    fi

    printf "\r${YELLOW}[seed]${NC} %s status: %-10s stage: %-20s elapsed: %ds …" \
      "$label" "$run_status" "$run_stage" "$elapsed"
    sleep $POLL_INTERVAL
    elapsed=$((elapsed + POLL_INTERVAL))
  done
  echo ""
  warn "$label timed out after ${MAX_POLL_SECONDS}s."
  return 1
}

# ── 7. Generate outline (map-reduce over the indexed document) ──────────────

log "Generating course outline (chapters/lessons draft) …"
OUTLINE_RESP=$(call POST "/api/courses/$COURSE_ID/outline/generate" \
  -H "Content-Type: application/json" -d '{}')
OUTLINE_RUN_ID=$(echo "$OUTLINE_RESP" | jq -r '.run_id // empty')

if [[ -z "$OUTLINE_RUN_ID" ]]; then
  warn "Could not start outline generation. Response: $OUTLINE_RESP"
  warn "Skipping course builder — the demo course will only have the indexed document."
  echo ""
  log "Done! Demo content loaded:"
  log "  Course: Bitcoin Standard — Demo (id: $COURSE_ID)"
  log "  Document: bitcoin_whitepaper.pdf (id: $DOC_ID)"
  exit 0
fi

if ! poll_run "$OUTLINE_RUN_ID" "Outline generation"; then
  warn "Continuing without AI-authored lessons — the demo course will only have the indexed document."
  exit 0
fi

# ── 8. Generate lesson content for every draft lesson ────────────────────────

log "Generating lesson content (Markdown + quiz per lesson) …"
CONTENT_RESP=$(call POST "/api/courses/$COURSE_ID/content/generate" \
  -H "Content-Type: application/json" -d '{}')
CONTENT_RUN_ID=$(echo "$CONTENT_RESP" | jq -r '.run_id // empty')

if [[ -z "$CONTENT_RUN_ID" ]]; then
  warn "Could not start content generation. Response: $CONTENT_RESP"
  exit 0
fi

if ! poll_run "$CONTENT_RUN_ID" "Content generation"; then
  warn "Some lessons may be in 'needs_review' — review them before publishing."
  exit 0
fi

# ── 9. Publish chapters whose lessons all passed the groundedness judge ─────

log "Publishing course …"
PUBLISH_RESP=$(call POST "/api/courses/$COURSE_ID/publish")
PUBLISHED_CH=$(echo "$PUBLISH_RESP" | jq -r '.published_chapters // 0')
PUBLISHED_LS=$(echo "$PUBLISH_RESP" | jq -r '.published_lessons // 0')
SKIPPED_CH=$(echo "$PUBLISH_RESP" | jq -r '.skipped_chapters // 0')

# Courses start as private: let every demo student enrol.
call PATCH "/api/courses/$COURSE_ID/enrolment" \
  -H "Content-Type: application/json" \
  -d '{"access": "open"}' >/dev/null

log "Published $PUBLISHED_CH chapter(s), $PUBLISHED_LS lesson(s). $SKIPPED_CH chapter(s) need review."

echo ""
log "Done! Demo content loaded:"
log "  Course: Bitcoin Standard — Demo (id: $COURSE_ID)"
log "  Document: bitcoin_whitepaper.pdf (id: $DOC_ID)"
log "  Chapters published: $PUBLISHED_CH ($SKIPPED_CH pending review)"
log ""
log "Open the platform at http://localhost:3000 and start exploring."
