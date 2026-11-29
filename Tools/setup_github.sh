#!/usr/bin/env bash
# One-time GitHub setup the owner runs himself (Claude's auto mode may not add keys/secrets):
#   bash Tools/setup_github.sh <BOT_TOKEN>
# - deploy keys: migration push + server state backup -> private TelaGram-src; CI/server publish -> public TelegramAero
# - secrets: SRC_PUSH_KEY on the fork (one-time migrate workflow), DIST_DEPLOY_KEY on the private repo (CI publish)
# - bot.env for tools/deploy_server.py (the token goes only to the server, never into the APK)
set -euo pipefail
TOKEN="${1:?usage: setup_github.sh <BOT_TOKEN>}"
S="$HOME/.claude/telagram-secrets"
for k in src_push dist_push state_push; do [[ -f $S/$k ]] || { echo "missing $S/$k"; exit 1; }; done
gh repo deploy-key add "$S/src_push.pub" -R Plaaaaaag/TelaGram-src -w -t "migration from fork"
gh repo deploy-key add "$S/state_push.pub" -R Plaaaaaag/TelaGram-src -w -t "server state backup"
gh repo deploy-key add "$S/dist_push.pub" -R Plaaaaaag/TelegramAero -w -t "CI + server publish"
gh secret set SRC_PUSH_KEY -R Plaaaaaag/TelegramAero < "$S/src_push"
gh secret set DIST_DEPLOY_KEY -R Plaaaaaag/TelaGram-src < "$S/dist_push"
printf 'BOT_TOKEN=%s\nOWNER_ID=8761087989\n' "$TOKEN" > "$S/bot.env"
echo "done: keys, secrets and bot.env are set"
