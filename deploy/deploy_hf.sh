#!/usr/bin/env bash
# Deploy vāk to a Hugging Face Docker Space.
#
#   ./deploy/deploy_hf.sh <hf-username>/<space-name>
#
# Needs: `hf auth login` done once. Creates the Space if missing (public: the
# free tier cannot serve a private Space to other users; keys stay in Secrets),
# pushes secrets from .env, and uploads only what the container needs.
set -euo pipefail

SPACE="${1:?usage: deploy_hf.sh <user>/<space>}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

# Keys copied from .env into Space secrets (only ones that are set)
SECRETS=(
  GROQ_API_KEY CEREBRAS_API_KEY OPENROUTER_API_KEY DEEPGRAM_API_KEY CARTESIA_API_KEY
  TURSO_DATABASE_URL TURSO_AUTH_TOKEN
  FIREBASE_API_KEY FIREBASE_PROJECT_ID FIREBASE_APP_ID FIREBASE_AUTH_DOMAIN
  FIREBASE_STORAGE_BUCKET FIREBASE_MESSAGING_SENDER_ID FIREBASE_MEASUREMENT_ID
  TELEGRAM_BOT_TOKEN TELEGRAM_WEBHOOK_SECRET NOTION_API_KEY NOTION_DATABASE_ID NOTION_PAGE_ID
)

echo "==> Staging build context"
mkdir -p "$STAGE/deploy"
rsync -a --exclude '__pycache__' --exclude 'data/' "$ROOT/backend" "$STAGE/"
rsync -a "$ROOT/web_test" "$STAGE/"
cp "$ROOT/Dockerfile" "$STAGE/"
cp "$ROOT/deploy/build_frontend.py" "$STAGE/deploy/"
cp "$ROOT/deploy/hf_space_README.md" "$STAGE/README.md"

echo "==> Ensuring Space $SPACE exists"
hf repo create "$SPACE" --repo-type space --space-sdk docker --public --exist-ok

echo "==> Syncing secrets from .env"
python3 - "$SPACE" "$ROOT/.env" "${SECRETS[@]}" <<'EOF'
import sys
from dotenv import dotenv_values
from huggingface_hub import HfApi

space, env_path, *keys = sys.argv[1:]
env = dotenv_values(env_path)
api = HfApi()
for key in keys:
    if env.get(key):
        api.add_space_secret(space, key, env[key])
        print(f"  set {key}")
EOF

echo "==> Uploading"
hf upload "$SPACE" "$STAGE" . --repo-type space --delete '*' --commit-message "deploy $(git -C "$ROOT" rev-parse --short HEAD)"

OWNER="${SPACE%%/*}"; NAME="${SPACE##*/}"
URL="https://$(echo "$OWNER-$NAME" | tr '[:upper:]_.' '[:lower:]--').hf.space"
echo "==> Done. Build logs: https://huggingface.co/spaces/$SPACE"
echo "    App: $URL/test/   Health: $URL/health"
