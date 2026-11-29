#!/usr/bin/env bash
# TelaGram server installer for a fresh Ubuntu 22.04/24.04 VPS (run as root).
# Normally started by tools/deploy_server.py from the owner's PC, which first uploads:
#   /var/lib/telagram/config.env  /var/lib/telagram/keys/dist_push  /var/lib/telagram/keys/state_push
# Usage: install.sh <public-ip> [https-port, default 8443]
# Safe to re-run: keeps users.json, restores it from the private "state" branch only when missing.
set -euo pipefail
IP="${1:?public IP required}"
PORT="${2:-8443}"
DATA=/var/lib/telagram
CODE=/opt/telagram
PUB_REPO=Plaaaaaag/TelegramAero
SRC_REPO=Plaaaaaag/TelaGram-src
# GitHub's published ed25519 host key (docs.github.com "GitHub's SSH key fingerprints")
GH_FP="SHA256:+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU"

[[ $IP =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "bad IP: $IP"; exit 1; }
HOST="${IP//./-}.sslip.io"
for f in config.env keys/dist_push keys/state_push; do [[ -s $DATA/$f ]] || { echo "missing $DATA/$f (upload it first)"; exit 1; }; done

export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
# shortcut: caddy from Ubuntu universe (2.6.x), switch to the official caddy apt repo if a newer TLS feature is ever needed
apt-get install -y -qq git python3 caddy openssh-client >/dev/null

# pin github.com host key system-wide (git over ssh with StrictHostKeyChecking=yes)
if ! ssh-keygen -F github.com -f /etc/ssh/ssh_known_hosts >/dev/null 2>&1; then
  k=$(ssh-keyscan -t ed25519 github.com 2>/dev/null)
  fp=$(echo "$k" | ssh-keygen -lf - | awk '{print $2}')
  [[ $fp == "$GH_FP" ]] || { echo "github.com host key mismatch: $fp"; exit 1; }
  echo "$k" >> /etc/ssh/ssh_known_hosts
fi

id telagram >/dev/null 2>&1 || useradd --system --home "$DATA" --shell /usr/sbin/nologin telagram
mkdir -p "$DATA/keys"
chmod 700 "$DATA" "$DATA/keys"; chmod 600 "$DATA"/keys/* "$DATA/config.env"

gitk() { local key=$1; shift; GIT_SSH_COMMAND="ssh -i $DATA/keys/$key -o IdentitiesOnly=yes" git "$@"; }

# code (public, read-only https) -> auto-updated by the timer
if [[ -d $CODE/.git ]]; then git -C "$CODE" fetch -q origin master && git -C "$CODE" reset -q --hard origin/master
else git clone -q --depth 1 "https://github.com/$PUB_REPO.git" "$CODE"; fi

# ban list working copy (public repo over ssh with write key)
[[ -d $DATA/dist/.git ]] || gitk dist_push clone -q --depth 20 "git@github.com:$PUB_REPO.git" "$DATA/dist"

# private state backup (users.json), branch "state"
if [[ ! -d $DATA/state/.git ]]; then
  if gitk state_push ls-remote --exit-code "git@github.com:$SRC_REPO.git" state >/dev/null 2>&1; then
    gitk state_push clone -q --depth 5 -b state "git@github.com:$SRC_REPO.git" "$DATA/state"
  else
    git init -q -b state "$DATA/state"
    git -C "$DATA/state" remote add origin "git@github.com:$SRC_REPO.git"
  fi
fi
if [[ ! -s $DATA/users.json && -s $DATA/state/users.json ]]; then cp "$DATA/state/users.json" "$DATA/users.json"; echo "users restored from backup"; fi
[[ -s $DATA/users.json ]] || echo '{}' > "$DATA/users.json"
chown -R telagram:telagram "$DATA"

cat > /etc/systemd/system/telagram.service <<EOF
[Unit]
Description=TelaGram owner server
After=network-online.target
Wants=network-online.target
[Service]
User=telagram
Environment=TELAGRAM_DATA=$DATA
ExecStart=/usr/bin/python3 $CODE/server/telagram_server.py
Restart=always
RestartSec=3
[Install]
WantedBy=multi-user.target
EOF

cat > /etc/systemd/system/telagram-update.service <<EOF
[Unit]
Description=TelaGram server auto-update from GitHub
[Service]
Type=oneshot
ExecStart=/bin/bash $CODE/server/update.sh
EOF

cat > /etc/systemd/system/telagram-update.timer <<EOF
[Unit]
Description=TelaGram server auto-update every 5 min
[Timer]
OnBootSec=2min
OnUnitActiveSec=5min
[Install]
WantedBy=timers.target
EOF

# port 80 is needed once for the Let's Encrypt HTTP challenge
busy=$(ss -ltnpH 'sport = :80' | grep -v caddy || true)
[[ -z $busy ]] || { echo "port 80 is used by something else: $busy"; echo "free it or put the panel behind that web server"; exit 1; }
cat > /etc/caddy/Caddyfile <<EOF
{
	http_port 80
}
$HOST:$PORT {
	reverse_proxy 127.0.0.1:8787
}
# other services on this host (vpnbot subscription, ACME webroot) keep their own sites here
import /etc/caddy/conf.d/*.caddy
EOF
mkdir -p /etc/caddy/conf.d

if command -v ufw >/dev/null && ufw status | grep -q "Status: active"; then ufw allow 80/tcp >/dev/null; ufw allow "$PORT/tcp" >/dev/null; fi

systemctl daemon-reload
systemctl enable -q --now telagram.service telagram-update.timer
systemctl restart telagram.service
systemctl enable -q caddy && systemctl restart caddy

for i in $(seq 1 30); do
  curl -fsS "https://$HOST:$PORT/health" >/dev/null 2>&1 && { echo "OK https://$HOST:$PORT"; exit 0; }
  sleep 3
done
echo "server started but https://$HOST:$PORT/health is not answering yet (certificate?)"; journalctl -u caddy -n 20 --no-pager; exit 2
