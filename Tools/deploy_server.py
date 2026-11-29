"""Put the TelaGram server on a (new) VPS in one command and point every installed app at it.

  python -I Tools/deploy_server.py <ip> [--user root] [--port 8443] [--password-file FILE] [--no-switch]

Secrets come from %USERPROFILE%\\.claude\\telagram-secrets (never from the repo):
  bot.env          BOT_TOKEN=...  OWNER_ID=...   (written by the owner)
  admin_password   panel password (created randomly on first run and printed once)
  dist_push, state_push   deploy keys (public repo write / private repo "state" branch)
  vps-<ip>.txt or --password-file: root password for the VPS (first line)
Steps: upload config + keys, run server/install.sh (code then auto-updates from GitHub every 5 min, users restored
from the private backup), then write access/server.json in the public repo so the apps switch to the new host.
"""
import argparse
import base64
import hashlib
import io
import json
import os
import secrets
import subprocess
import sys

import paramiko

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))
import telagram_server  # noqa: E402  (hash_password, parse_env)

SECRETS = os.path.join(os.path.expanduser("~"), ".claude", "telagram-secrets")
PUB_REPO = "Plaaaaaag/TelegramAero"


def secret(name, required=True):
    p = os.path.join(SECRETS, name)
    if not os.path.isfile(p):
        if required:
            sys.exit(f"missing {p}")
        return None
    return open(p, encoding="utf-8").read()


def run(ssh, cmd, timeout=900):
    _, out, err = ssh.exec_command(cmd, timeout=timeout)
    for line in iter(out.readline, ""):
        print("  |", line.rstrip())
    code = out.channel.recv_exit_status()
    e = err.read().decode(errors="replace").strip()
    if e:
        print("  ! " + e[-2000:].replace("\n", "\n  ! "))
    return code


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("ip")
    ap.add_argument("--user", default="root")
    ap.add_argument("--port", type=int, default=8443)
    ap.add_argument("--password-file")
    ap.add_argument("--no-switch", action="store_true", help="do not change access/server.json")
    a = ap.parse_args()

    bot = telagram_server.parse_env(secret("bot.env"))
    if not bot.get("BOT_TOKEN") or not bot.get("OWNER_ID", "").isdigit():
        sys.exit("bot.env needs BOT_TOKEN=... and OWNER_ID=<digits>")
    pw_path = os.path.join(SECRETS, "admin_password")
    if not os.path.isfile(pw_path):
        with open(pw_path, "w", encoding="utf-8") as f:
            f.write(secrets.token_urlsafe(12))
        print("new panel password saved to", pw_path)
    admin_pw = open(pw_path, encoding="utf-8").read().strip()
    config = (f"BOT_TOKEN={bot['BOT_TOKEN']}\nOWNER_ID={bot['OWNER_ID']}\n"
              f"ADMIN_PASS={telagram_server.hash_password(admin_pw)}\nLISTEN_PORT=8787\n")

    pwf = a.password_file or os.path.join(os.path.expanduser("~"), ".claude", f"vps-{a.ip}.txt")
    lines = open(pwf, encoding="utf-8").read().splitlines()
    # vps-<ip>.txt files are "key: value" lines; a plain file is just the password
    kv = dict(l.split(":", 1) for l in lines if ":" in l)
    password = (kv.get("password") or lines[0]).strip()

    t = paramiko.Transport((a.ip, 22))
    t.connect()
    key = t.get_remote_server_key()
    fp = "SHA256:" + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip("=")
    known = os.path.join(SECRETS, "known_hosts.json")
    pins = json.load(open(known)) if os.path.isfile(known) else {}
    if a.ip in pins and pins[a.ip] != fp:
        sys.exit(f"host key changed for {a.ip}: {fp} (pinned {pins[a.ip]})")
    if a.ip not in pins:
        print("first connection, host key", fp, "(pinned now)")
        pins[a.ip] = fp
        json.dump(pins, open(known, "w"), indent=1)
    t.auth_password(a.user, password)
    ssh = paramiko.SSHClient()
    ssh._transport = t

    sftp = paramiko.SFTPClient.from_transport(t)
    run(ssh, "mkdir -p /var/lib/telagram/keys /opt/telagram-install && chmod 700 /var/lib/telagram /var/lib/telagram/keys")
    sftp.putfo(io.BytesIO(config.encode()), "/var/lib/telagram/config.env")
    for k in ("dist_push", "state_push"):
        sftp.putfo(io.BytesIO(secret(k).encode()), f"/var/lib/telagram/keys/{k}")
    for f in ("install.sh", "update.sh", "telagram_server.py"):
        sftp.put(os.path.join(ROOT, "server", f), f"/opt/telagram-install/{f}")
    run(ssh, "chmod 600 /var/lib/telagram/config.env /var/lib/telagram/keys/*")

    print("installing ...")
    code = run(ssh, f"tr -d '\\r' < /opt/telagram-install/install.sh > /opt/telagram-install/i.sh && bash /opt/telagram-install/i.sh {a.ip} {a.port}")
    t.close()
    if code != 0:
        sys.exit(f"install.sh exit {code}")

    url = f"https://{a.ip.replace('.', '-')}.sslip.io:{a.port}"
    print("panel:", url, " password file:", pw_path)
    if a.no_switch:
        return
    body = json.dumps({"server": url}, indent=2) + "\n"
    cur = subprocess.run(["gh", "api", f"repos/{PUB_REPO}/contents/access/server.json", "--jq", ".sha"],
                         capture_output=True, text=True)
    args = ["gh", "api", "-X", "PUT", f"repos/{PUB_REPO}/contents/access/server.json",
            "-f", f"message=Server -> {url}", "-f", "content=" + base64.b64encode(body.encode()).decode()]
    if cur.returncode == 0 and cur.stdout.strip():
        args += ["-f", "sha=" + cur.stdout.strip()]
    r = subprocess.run(args, capture_output=True, text=True)
    print("access/server.json:", "updated" if r.returncode == 0 else "FAILED " + r.stderr.strip())


if __name__ == "__main__":
    main()
