#!/usr/bin/env bash
# Pull new server code from the public repo; restart only when the server code changed and its selftest passes.
# Data in /var/lib/telagram is untouched, so users and logins survive every update.
set -euo pipefail
CODE=/opt/telagram
git -C "$CODE" fetch -q --depth 1 origin master
old=$(git -C "$CODE" rev-parse HEAD:server)
new=$(git -C "$CODE" rev-parse FETCH_HEAD:server)
[[ $old == "$new" ]] && { git -C "$CODE" reset -q --hard FETCH_HEAD; exit 0; }
tmp=$(mktemp)
git -C "$CODE" show FETCH_HEAD:server/telagram_server.py > "$tmp"
python3 "$tmp" --selftest || { echo "new server code failed selftest, staying on $old"; rm -f "$tmp"; exit 1; }
rm -f "$tmp"
git -C "$CODE" reset -q --hard FETCH_HEAD
systemctl restart telagram.service
echo "updated to $new"
