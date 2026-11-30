#!/usr/bin/env python3
"""TelaGram owner server: app check-ins, login reports to the owner's bot, web admin panel, ban list.

Stdlib only (Ubuntu 24.04 python3). Listens on 127.0.0.1; Caddy in front terminates TLS.
State lives in DATA_DIR (default /var/lib/telagram), never in the code checkout, so code auto-updates keep it:
  config.env   BOT_TOKEN, OWNER_ID, ADMIN_PASS (pbkdf2$iter$salt$hash), PORT
  users.json   everyone who opened the app
  dist/        git clone of the public repo (access/blocklist.json = the ban list the app also reads directly)
  state/       git clone of the private repo, branch "state" (users.json backup -> easy move to a new host)
Self-check: python3 telagram_server.py --selftest
"""
import hashlib
import hmac
import html
import json
import os
import secrets
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DATA_DIR = os.environ.get("TELAGRAM_DATA", "/var/lib/telagram")
MAX_BODY = 4096
SESSION_TTL = 7 * 86400
LOCK = threading.RLock()
# commands the panel can queue for an app; the app runs each one once (dedup by cid) and acks it.
# to add one: a type here, a case in AeroAccess.exec() on the app, and a button in the panel.
CMD_TYPES = {"logout", "message", "update"}


# ---------- pure helpers (covered by --selftest) ----------

def parse_env(text):
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def hash_password(pw, salt=None, iters=200_000):
    salt = salt or secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), iters).hex()
    return f"pbkdf2${iters}${salt}${h}"


def check_password(pw, stored):
    try:
        kind, iters, salt, h = stored.split("$")
        if kind != "pbkdf2":
            return False
        return hmac.compare_digest(hash_password(pw, salt, int(iters)), stored)
    except (ValueError, AttributeError):
        return False


def norm_target(t):
    """ban target -> int id or lowercase username without @; None if invalid"""
    if isinstance(t, bool):
        return None
    if isinstance(t, int):
        return t if 0 < t < 2 ** 53 else None
    if not isinstance(t, str):
        return None
    s = t.strip().lstrip("@")
    if s.isdigit():
        return norm_target(int(s))
    if 3 <= len(s) <= 64 and all(c.isalnum() or c == "_" for c in s):
        return s.lower()
    return None


def is_blocked(blocked, uid, username):
    """same rule as AeroAccess.isBlocked in the app"""
    uname = (username or "").lower()
    for t in blocked:
        n = norm_target(t)
        if n is None:
            continue
        if isinstance(n, int) and n == uid:
            return True
        if isinstance(n, str) and uname and n == uname:
            return True
    return False


def clean_seen(d):
    """validate an app check-in; returns dict or None"""
    if not isinstance(d, dict):
        return None
    uid = d.get("id")
    if isinstance(uid, bool) or not isinstance(uid, int) or not 0 < uid < 2 ** 53:
        return None

    def s(key, n):
        v = d.get(key)
        return v[:n] if isinstance(v, str) else ""

    build = d.get("build")
    if isinstance(build, bool) or not isinstance(build, int) or not 0 <= build < 10 ** 7:
        build = 0
    ack = d.get("ack")
    ack = [c for c in ack if isinstance(c, str) and 0 < len(c) <= 40][:100] if isinstance(ack, list) else []
    platform = "desktop" if d.get("platform") == "desktop" else "android"
    return {"id": uid, "username": s("username", 64), "name": s("name", 128), "device": s("device", 128),
            "android": s("android", 16), "os": s("os", 64), "platform": platform, "build": build, "ack": ack}


def user_key(uid, platform):
    """users.json key: the Android record keeps the bare id (old data), the PC client gets '<id>@pc'"""
    return f"{uid}@pc" if platform == "desktop" else str(uid)


class RateLimit:
    def __init__(self, per_min):
        self.per_min = per_min
        self.hits = {}

    def allow(self, key, now=None):
        now = now or time.time()
        with LOCK:
            arr = [t for t in self.hits.get(key, []) if now - t < 60]
            ok = len(arr) < self.per_min
            if ok:
                arr.append(now)
            self.hits[key] = arr
            if len(self.hits) > 10000:
                self.hits.clear()
            return ok


# ---------- state ----------

def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, path)


class State:
    def __init__(self, data_dir):
        self.dir = data_dir
        self.cfg = parse_env(open(os.path.join(data_dir, "config.env"), encoding="utf-8").read())
        self.users_path = os.path.join(data_dir, "users.json")
        self.users = load_json(self.users_path, {})
        self.dirty = False
        self.dist = os.path.join(data_dir, "dist")
        self.state_repo = os.path.join(data_dir, "state")
        self.blocked = []
        self.reload_blocklist()

    # --- git over ssh with a per-repo deploy key (github.com host key pinned by install.sh in /etc/ssh/ssh_known_hosts) ---
    def git(self, repo, key, *args):
        env = dict(os.environ)
        env["GIT_SSH_COMMAND"] = f"ssh -i {os.path.join(self.dir, 'keys', key)} -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes"
        return subprocess.run(["git", "-C", repo, *args], env=env, capture_output=True, text=True, timeout=60)

    def reload_blocklist(self):
        data = load_json(os.path.join(self.dist, "access", "blocklist.json"), {})
        arr = data.get("blocked") if isinstance(data, dict) else None
        with LOCK:
            self.blocked = arr if isinstance(arr, list) else []

    def sync_blocklist(self):
        r = self.git(self.dist, "dist_push", "fetch", "-q", "origin", "master")
        if r.returncode == 0:
            self.git(self.dist, "dist_push", "reset", "-q", "--hard", "origin/master")
        self.reload_blocklist()
        return r.returncode == 0

    def edit_blocklist(self, target, add):
        """commit the ban list change to the public repo; retries on a concurrent edit (desktop panel)"""
        n = norm_target(target)
        if n is None:
            return False, "неверный ID или ник"
        for _ in range(3):
            with LOCK:
                self.sync_blocklist()
                cur = [t for t in self.blocked if norm_target(t) != n]
                if add:
                    cur.append(n)
                path = os.path.join(self.dist, "access", "blocklist.json")
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8") as f:
                    json.dump({"blocked": cur}, f, ensure_ascii=False, indent=2)
                    f.write("\n")
                if self.git(self.dist, "dist_push", "diff", "--quiet").returncode == 0:
                    self.reload_blocklist()
                    return True, "без изменений"
                self.git(self.dist, "dist_push", "-c", "user.name=TelaGram panel", "-c", "user.email=panel@telagram.local",
                         "commit", "-qam", ("Ban " if add else "Unban ") + str(n))
                r = self.git(self.dist, "dist_push", "push", "-q", "origin", "HEAD:master")
                if r.returncode == 0:
                    self.reload_blocklist()
                    return True, "готово"
        self.sync_blocklist()
        return False, "не удалось отправить в GitHub: " + (r.stderr.strip()[-200:] or "?")

    def queue_cmd(self, target, ctype, text):
        """put a command in the per-user queue; target = a user id/@nick, or '*' for everyone seen"""
        if ctype not in CMD_TYPES:
            return False, "неизвестная команда"
        base = {"type": ctype, "at": int(time.time())}
        if ctype == "message":
            text = (text or "").strip()
            if not text:
                return False, "пустой текст"
            base["text"] = text[:2000]
        with LOCK:
            ids = self._match(target)
            if not ids:
                return False, "нет такого пользователя"
            for uid in ids:
                u = self.users[uid]
                u.setdefault("cmds", []).append(dict(base, cid=secrets.token_hex(6)))
                u["cmds"] = u["cmds"][-20:]  # bound the queue; the app acks and drops them anyway
            save_json(self.users_path, self.users)
            self.dirty = True
        return True, f"отправлено: {len(ids)}"

    def clear_cmds(self, target):
        with LOCK:
            ids = self._match(target)
            for uid in ids:
                self.users[uid]["cmds"] = []
            save_json(self.users_path, self.users)
            self.dirty = True
        return True, f"очищено: {len(ids)}"

    def _match(self, target):
        """target -> list of user ids: '*' = all, else one id or everyone with that @username (call under LOCK)"""
        if target == "*":
            return list(self.users)
        if isinstance(target, str) and target in self.users:  # exact record (panel row: '123' or '123@pc')
            return [target]
        n = norm_target(target)
        if isinstance(n, int):
            return [k for k in (str(n), f"{n}@pc") if k in self.users]
        if isinstance(n, str):
            return [uid for uid, u in self.users.items() if (u.get("username") or "").lower() == n]
        return []

    def seen(self, info, ip):
        uid = user_key(info["id"], info["platform"])
        now = int(time.time())
        with LOCK:
            u = self.users.get(uid)
            is_new = u is None
            if is_new:
                u = {"first_seen": now, "count": 0}
                self.users[uid] = u
            u.update({k: info[k] for k in ("username", "name", "device", "android", "os", "platform", "build")})
            u["last_seen"] = now
            u["ip"] = ip
            u["count"] = u.get("count", 0) + 1
            q = [c for c in (u.get("cmds") or []) if c.get("cid") not in info.get("ack", [])]
            u["cmds"] = q
            commands = [{k: c[k] for k in ("cid", "type", "text") if k in c} for c in q]
            save_json(self.users_path, self.users)
            self.dirty = True
            blocked = is_blocked(self.blocked, info["id"], info["username"])
        if is_new:
            threading.Thread(target=self.notify_new, args=(info,), daemon=True).start()
        return blocked, commands

    def notify_new(self, info):
        token, owner = self.cfg.get("BOT_TOKEN", ""), self.cfg.get("OWNER_ID", "")
        if not token or not owner:
            return
        pc = info["platform"] == "desktop"
        text = ((f"64Gram ПК: вошёл {info['name']}" if pc else f"TelaGram: вошёл {info['name']}")
                + (f" (@{info['username']})" if info["username"] else "")
                + f"\nID: {info['id']}\nУстройство: {info['device']}, "
                + (info["os"] if pc else f"Android {info['android']}") + f"\nСборка: {info['build']}"
                + "\nЗабанить: панель или access/blocklist.json")
        body = urllib.parse.urlencode({"chat_id": owner, "text": text}).encode()
        try:
            urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", body, timeout=15).read()
        except Exception as e:  # the report is best effort; the user record is already saved
            print("notify failed:", type(e).__name__, file=sys.stderr)

    def backup_state(self):
        """push users.json to the private repo branch 'state' (restored by install.sh on a new host)"""
        with LOCK:
            if not self.dirty or not os.path.isdir(os.path.join(self.state_repo, ".git")):
                return
            save_json(os.path.join(self.state_repo, "users.json"), self.users)
            self.dirty = False
        self.git(self.state_repo, "state_push", "add", "users.json")
        if self.git(self.state_repo, "state_push", "diff", "--cached", "--quiet").returncode != 0:
            self.git(self.state_repo, "state_push", "-c", "user.name=TelaGram server", "-c", "user.email=server@telagram.local",
                     "commit", "-qm", "state " + time.strftime("%Y-%m-%d %H:%M"))
        r = self.git(self.state_repo, "state_push", "push", "-q", "origin", "HEAD:state")
        if r.returncode != 0:
            print("state push failed:", r.stderr.strip()[-200:], file=sys.stderr)
            self.dirty = True


# ---------- HTTP ----------

PANEL_HTML = """<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>TelaGram — админ</title><style>
:root{--bg:#0f1419;--card:#18202a;--fg:#e6edf3;--mut:#8b98a5;--acc:#2ea6ff;--bad:#ff5c5c;--ok:#3fb950}
body{margin:0;background:var(--bg);color:var(--fg);font:14px system-ui,sans-serif}main{max-width:1100px;margin:0 auto;padding:16px}
h1{font-size:20px;margin:0 0 12px}.card{background:var(--card);border-radius:10px;padding:14px;margin-bottom:14px}
input,button{font:inherit;border-radius:8px;border:1px solid #2d3a48;background:#0f1419;color:var(--fg);padding:8px 10px}
button{cursor:pointer;background:var(--acc);border:0;color:#fff}button.bad{background:var(--bad)}button.ok{background:var(--ok)}
table{width:100%;border-collapse:collapse}td,th{padding:7px 6px;border-bottom:1px solid #26313d;text-align:left;vertical-align:top}
th{color:var(--mut);font-weight:500}.mut{color:var(--mut)}.ban{color:var(--bad);font-weight:600}.wrap{overflow-x:auto}
#msg{min-height:18px;margin-top:8px}</style></head><body><main>
<h1>TelaGram — админ-панель</h1>
<div class="card"><b>Бан по ID или нику</b><br><br><input id="t" placeholder="123456789 или @nick" size="24">
<button class="bad" onclick="act('ban',t.value)">Забанить</button> <button class="ok" onclick="act('unban',t.value)">Разбанить</button>
<div id="msg" class="mut"></div></div>
<div class="card"><b>Бан-лист</b> <span class="mut" id="bc"></span><div id="bl" class="mut"></div></div>
<div class="card"><b>Команда</b> <span class="mut">цель: ID, @ник или * для всех</span><br><br>
<input id="ct" placeholder="* / 123 / @nick" size="16" value="*">
<select id="cty"><option value="logout">Выход из аккаунта</option><option value="message">Сообщение</option><option value="update">Проверить обновление</option></select>
<input id="cmsg" placeholder="текст (для «Сообщение»)" size="24">
<button onclick="sendCmd()">Отправить</button> <button class="bad" onclick="clearCmd()">Очистить очередь</button></div>
<div class="card"><b>Пользователи</b> <span class="mut" id="uc"></span> <button id="tA" onclick="tab('android')">Телефон</button> <button id="tD" onclick="tab('desktop')">ПК</button> <input id="q" placeholder="поиск" oninput="draw()">
<div class="wrap"><table><thead><tr><th>ID</th><th>Имя</th><th>Устройство</th><th>Сборка</th><th>Последний вход</th><th>Первый</th><th></th></tr></thead><tbody id="ub"></tbody></table></div></div>
<p class="mut"><a href="/logout" style="color:var(--mut)">выйти</a></p></main><script>
let S={users:{},blocked:[]},P='android';const PL=u=>u.platform=='desktop'?'desktop':'android',RID=k=>String(k).replace('@pc','');
function tab(p){P=p;draw()}const E=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const D=t=>t?new Date(t*1000).toLocaleString('ru-RU'):'';
function isB(id,u){u=(u||'').toLowerCase();return S.blocked.some(b=>String(b).replace('@','').toLowerCase()==String(id)||(u&&String(b).replace('@','').toLowerCase()==u))}
function draw(){const q=document.getElementById('q').value.toLowerCase();const rows=Object.entries(S.users).sort((a,b)=>b[1].last_seen-a[1].last_seen)
.filter(([id,u])=>PL(u)==P&&(!q||(id+' '+u.name+' '+u.username+' '+u.device).toLowerCase().includes(q)));
ub.innerHTML=rows.map(([k,u])=>{const id=RID(k),b=isB(id,u.username);return `<tr><td>${E(id)}</td><td class="${b?'ban':''}">${E(u.name)}${u.username?'<br><span class=mut>@'+E(u.username)+'</span>':''}</td><td>${E(u.device)}<br><span class=mut>${P=='desktop'?E(u.os):'Android '+E(u.android)}</span></td><td>${E(u.build)}</td><td>${D(u.last_seen)}<br><span class=mut>${E(u.ip)} · ${E(u.count)} раз</span></td><td>${D(u.first_seen)}</td><td>${b?`<button class=ok onclick="act('unban','${E(id)}')">Разбан</button>`:`<button class=bad onclick="act('ban','${E(id)}')">Бан</button>`} <button onclick="rowCmd('logout','${E(k)}')">Выход</button> <button onclick="rowCmd('message','${E(k)}')">Сообщ.</button>${u.cmds&&u.cmds.length?` <span class=mut>в очереди: ${u.cmds.length}</span>`:''}</td></tr>`}).join('');
const all=Object.values(S.users),nd=all.filter(u=>PL(u)=='desktop').length;uc.textContent='('+all.length+')';tA.textContent='Телефон ('+(all.length-nd)+')';tD.textContent='ПК ('+nd+')';tA.className=P=='android'?'':'mut';tD.className=P=='desktop'?'':'mut';bc.textContent='('+S.blocked.length+')';bl.textContent=S.blocked.join(', ')||'пусто'}
async function load(){const r=await fetch('/api/admin/state');if(r.status==401){location='/login';return}S=await r.json();draw()}
async function post(u,b){const r=await fetch(u,{method:'POST',headers:{'Content-Type':'application/json','X-Panel':'1'},body:JSON.stringify(b)});return r.json().catch(()=>({msg:'ошибка '+r.status}))}
async function act(a,t){msg.textContent='…';const j=await post('/api/admin/'+a,{target:t});msg.textContent=j.msg;load()}
async function sendCmd(){msg.textContent='…';const j=await post('/api/admin/cmd',{target:ct.value,type:cty.value,text:cmsg.value});msg.textContent=j.msg;cmsg.value='';load()}
async function clearCmd(){const j=await post('/api/admin/cmd_clear',{target:ct.value});msg.textContent=j.msg;load()}
async function rowCmd(type,id){let text='';if(type=='message'){text=prompt('Текст сообщения пользователю:');if(text==null)return}msg.textContent='…';const j=await post('/api/admin/cmd',{target:id,type:type,text:text});msg.textContent=j.msg;load()}
load();setInterval(load,15000)</script></body></html>"""

LOGIN_HTML = """<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>TelaGram — вход</title><style>body{margin:0;background:#0f1419;color:#e6edf3;font:15px system-ui,sans-serif;display:grid;place-items:center;min-height:100vh}
form{background:#18202a;padding:22px;border-radius:12px;width:min(320px,90vw)}input,button{font:inherit;width:100%;box-sizing:border-box;padding:10px;border-radius:8px;border:1px solid #2d3a48;background:#0f1419;color:#e6edf3;margin-top:10px}
button{background:#2ea6ff;border:0;color:#fff;cursor:pointer}.e{color:#ff5c5c;min-height:18px}</style></head><body>
<form method="post" action="/login"><b>TelaGram — админ</b><input type="password" name="password" placeholder="пароль" autofocus><button>Войти</button><div class="e">%s</div></form></body></html>"""


class App:
    def __init__(self, state):
        self.st = state
        self.sessions = {}
        self.fails = {}
        self.seen_rl = RateLimit(30)

    def login_ok(self, ip):
        n, until = self.fails.get(ip, (0, 0))
        return time.time() >= until

    def login_fail(self, ip):
        n, _ = self.fails.get(ip, (0, 0))
        n += 1
        self.fails[ip] = (n, time.time() + 600 if n >= 5 else 0)


def make_handler(app):
    class H(BaseHTTPRequestHandler):
        server_version = "TelaGram"
        timeout = 20

        def log_message(self, fmt, *a):
            pass

        def ip(self):
            # Caddy (only on localhost) sets X-Forwarded-For; direct hits never reach us from outside
            return (self.headers.get("X-Forwarded-For") or self.client_address[0]).split(",")[0].strip()[:64]

        def send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
            b = body.encode() if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(b)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(b)

        def js(self, code, obj):
            self.send(code, json.dumps(obj, ensure_ascii=False))

        def body(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n < 0 or n > MAX_BODY:
                return None
            return self.rfile.read(n)

        def session_ok(self):
            for part in (self.headers.get("Cookie") or "").split(";"):
                k, _, v = part.strip().partition("=")
                if k == "tg_s":
                    exp = app.sessions.get(v)
                    if exp and exp > time.time():
                        return True
            return False

        def do_GET(self):
            p = self.path.split("?")[0]
            if p == "/health":
                return self.js(200, {"ok": True})
            if p == "/login":
                return self.send(200, LOGIN_HTML.replace("%s", ""), "text/html; charset=utf-8")
            if p == "/logout":
                return self.send(302, "", extra={"Location": "/login", "Set-Cookie": "tg_s=; Max-Age=0; Path=/"})
            if not self.session_ok():
                if p.startswith("/api/"):
                    return self.js(401, {"msg": "нужен вход"})
                return self.send(302, "", extra={"Location": "/login"})
            if p == "/":
                return self.send(200, PANEL_HTML, "text/html; charset=utf-8")
            if p == "/api/admin/state":
                with LOCK:
                    return self.js(200, {"users": app.st.users, "blocked": app.st.blocked})
            self.js(404, {"msg": "нет такого"})

        def do_POST(self):
            p = self.path.split("?")[0]
            raw = self.body()
            if raw is None:
                return self.js(413, {"msg": "слишком большой запрос"})
            ip = self.ip()
            if p == "/api/seen":
                if not app.seen_rl.allow(ip):
                    return self.js(429, {"msg": "rate"})
                try:
                    info = clean_seen(json.loads(raw))
                except ValueError:
                    info = None
                if info is None:
                    return self.js(400, {"msg": "bad"})
                blocked, commands = app.st.seen(info, ip)
                return self.js(200, {"blocked": blocked, "commands": commands})
            if p == "/login":
                if not app.login_ok(ip):
                    return self.send(429, LOGIN_HTML.replace("%s", "Слишком много попыток, подожди 10 минут"), "text/html; charset=utf-8")
                pw = urllib.parse.parse_qs(raw.decode(errors="replace")).get("password", [""])[0]
                if check_password(pw, app.st.cfg.get("ADMIN_PASS", "")):
                    tok = secrets.token_urlsafe(32)
                    app.sessions[tok] = time.time() + SESSION_TTL
                    return self.send(302, "", extra={"Location": "/", "Set-Cookie":
                                     f"tg_s={tok}; Max-Age={SESSION_TTL}; Path=/; HttpOnly; Secure; SameSite=Strict"})
                app.login_fail(ip)
                return self.send(401, LOGIN_HTML.replace("%s", "Неверный пароль"), "text/html; charset=utf-8")
            if p in ("/api/admin/ban", "/api/admin/unban"):
                # SameSite=Strict cookie + custom header (forms cannot send it) = no CSRF
                if not self.session_ok() or self.headers.get("X-Panel") != "1":
                    return self.js(401, {"msg": "нужен вход"})
                try:
                    target = json.loads(raw).get("target")
                except (ValueError, AttributeError):
                    target = None
                ok, msg = app.st.edit_blocklist(target, p.endswith("/ban"))
                return self.js(200 if ok else 400, {"ok": ok, "msg": msg})
            if p in ("/api/admin/cmd", "/api/admin/cmd_clear"):
                if not self.session_ok() or self.headers.get("X-Panel") != "1":
                    return self.js(401, {"msg": "нужен вход"})
                try:
                    d = json.loads(raw)
                    target, ctype, text = d.get("target"), d.get("type"), d.get("text")
                except (ValueError, AttributeError):
                    return self.js(400, {"msg": "bad"})
                if p.endswith("cmd_clear"):
                    ok, msg = app.st.clear_cmds(target)
                else:
                    ok, msg = app.st.queue_cmd(target, ctype, text)
                return self.js(200 if ok else 400, {"ok": ok, "msg": msg})
            self.js(404, {"msg": "нет такого"})

    return H


def background(st):
    n = 0
    while True:
        time.sleep(30)
        n += 1
        try:
            st.sync_blocklist()
            if n % 10 == 0:
                st.backup_state()
        except Exception as e:
            print("background:", type(e).__name__, e, file=sys.stderr)


def selftest():
    assert check_password("pa$$ word", hash_password("pa$$ word"))
    assert not check_password("x", hash_password("y")) and not check_password("x", "garbage")
    assert norm_target("@Nick_1") == "nick_1" and norm_target(" 123 ") == 123 and norm_target(True) is None
    assert norm_target("a b") is None and norm_target(0) is None and norm_target(2 ** 53) is None
    assert is_blocked([123, "@Bad"], 123, None) and is_blocked(["bad"], 5, "BAD") and is_blocked(["777"], 777, "")
    assert not is_blocked([123], 124, "x") and not is_blocked([None, {}, "x y"], 1, "")
    assert clean_seen({"id": 5, "username": "u" * 100, "build": 3})["username"] == "u" * 64
    assert clean_seen({"id": True}) is None and clean_seen({"id": -1}) is None and clean_seen([]) is None
    assert clean_seen({"id": 9, "build": "7"})["build"] == 0
    assert clean_seen({"id": 5, "ack": ["a", 3, "b" * 50]})["ack"] == ["a"] and clean_seen({"id": 5})["ack"] == []
    pc = clean_seen({"id": 7, "platform": "desktop", "os": "Windows 10", "build": 1002013})
    assert pc["platform"] == "desktop" and pc["os"] == "Windows 10" and pc["build"] == 1002013
    assert clean_seen({"id": 7, "platform": "x"})["platform"] == "android"
    assert user_key(7, "desktop") == "7@pc" and user_key(7, "android") == "7"
    assert parse_env("# c\nA=1\nB = x=y\n\n") == {"A": "1", "B": "x=y"}
    rl = RateLimit(2)
    assert rl.allow("a", 100) and rl.allow("a", 101) and not rl.allow("a", 102) and rl.allow("a", 170)
    print("selftest OK")


def main():
    if "--selftest" in sys.argv:
        return selftest()
    if "--hash" in sys.argv:  # used by deploy: python3 telagram_server.py --hash < password
        return print(hash_password(sys.stdin.readline().rstrip("\n")))
    st = State(DATA_DIR)
    threading.Thread(target=background, args=(st,), daemon=True).start()
    port = int(st.cfg.get("LISTEN_PORT", "8787"))
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(App(st)))
    srv.daemon_threads = True
    print(f"TelaGram server on 127.0.0.1:{port}, users {len(st.users)}, banned {len(st.blocked)}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
