#!/usr/bin/env python3
"""QuotaMaxxer setup: install, update and sign in the supported CLIs, from a terminal or a phone.

setup.py doctor                      JSON status of every CLI (installed, version, signed in)
setup.py web [--tunnel tailscale|cloudflare|none] [--email you@example.com] [--minutes 30]
             Serves a small setup page on 127.0.0.1 and, optionally, a tunnel to it.
             The page can only run fixed actions: install, update, sign in, test, refresh, stop.
             macOS, Linux and Windows.

Security: the page binds to localhost, every request needs a random token from the URL,
sign-in codes typed on the page go straight into the waiting sign-in process and are never
logged, and everything stops after --minutes or from the Stop button.
Python 3.9+ standard library only.
"""
import json, os, platform, re, secrets, shutil, signal, subprocess, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
IS_WIN = os.name == "nt"
if not IS_WIN:
    import pty, select
from pathlib import Path
from urllib.parse import urlparse, parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parent))
import usage  # noqa: E402

CLIS = {
    "claude": {"name": "Claude Code", "vendor": "Anthropic",
               "install": "curl -fsSL https://claude.ai/install.sh | bash",
               "login": ["auth", "login"], "flow": "paste",
               "tip": "Open the link, sign in, then paste the code the page shows."},
    "codex": {"name": "Codex", "vendor": "OpenAI",
              "install": "npm install -g @openai/codex",
              "login": ["login", "--device-auth"], "flow": "device",
              "tip": "Copy the code, open the link and paste it. If it's refused, turn on Device code "
                     "authorization in ChatGPT Settings > Security."},
    "grok": {"name": "Grok Build", "vendor": "SpaceXAI",
             "install": "curl -fsSL https://x.ai/cli/unified/install.sh | bash",
             "login": ["login", "--device-auth"], "flow": "device",
             "tip": "Open the link and sign in. Needs SuperGrok or X Premium+ for real limits."},
    "agy": {"name": "Antigravity", "vendor": "Google",
            "install": "curl -fsSL https://antigravity.google/cli/install.sh | bash",
            "login": ["login", "--no-browser"], "flow": "paste",
            "tip": "Open the link, sign in with Google, then paste the code the page shows."},
}
# Updates use each CLI's own updater where it has one; a shell command otherwise.
CLIS["claude"]["update"] = ["update"]
CLIS["grok"]["update"] = ["update"]
CLIS["agy"]["update"] = ["update"]
CLIS["codex"]["update_shell"] = "npm install -g @openai/codex@latest"
if sys.platform == "darwin" and shutil.which("brew"):
    CLIS["codex"]["install"] = "brew install --cask codex"
    CLIS["codex"]["update_shell"] = "brew upgrade --cask codex"
if IS_WIN:  # official PowerShell installers; all install for the current user, no admin prompt
    CLIS["claude"]["install"] = "irm https://claude.ai/install.ps1 | iex"
    CLIS["grok"]["install"] = "irm https://x.ai/cli/unified/install.ps1 | iex"
    CLIS["agy"]["install"] = "irm https://antigravity.google/cli/install.ps1 | iex"
AGY_MIN_USAGE = (1, 5, 22)  # first agy version with `agy usage`; older ones open the interactive app


def version_tuple(text):
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", text or "")
    return tuple(int(x) for x in m.groups()) if m else None

ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\x1b[=>()][0-9A-Za-z]?|\r")
URL = re.compile(r"https?://[^\s'\"<>]+")
DEVICE_CODE = re.compile(r"\b([A-Z0-9]{4}-[A-Z0-9]{4,5})\b")


def sh(cmd, timeout=20):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except Exception as e:  # missing binary, timeout
        return None, str(e)


def status_one(cli):
    path = usage.find_bin(cli)
    installed = os.path.isabs(path) and os.access(path, os.X_OK)
    s = {"cli": cli, "name": CLIS[cli]["name"], "installed": installed, "path": path if installed else None,
         "version": None, "signed_in": False, "detail": None}
    if not installed:
        return s
    rc, out = sh([path, "--version"])
    s["version"] = (out.strip().splitlines() or [""])[0][:60]
    if cli == "claude":
        rc, out = sh([path, "auth", "status"])
        try:
            d = json.loads(out)
            s["signed_in"] = bool(d.get("loggedIn"))
            s["detail"] = d.get("subscriptionType")
        except ValueError:
            s["detail"] = out.strip()[:80]
    elif cli == "codex":
        rc, out = sh([path, "login", "status"])
        s["signed_in"] = rc == 0 and "logged in" in out.lower()
        s["detail"] = out.strip().splitlines()[0][:80] if out.strip() else None
    elif cli == "grok":
        rc, out = sh([path, "whoami"])
        s["signed_in"] = rc == 0 and "logged in" in out.lower()
    elif cli == "agy":
        v = version_tuple(s["version"])
        if v and v < AGY_MIN_USAGE:
            s["detail"] = "too old to report usage: update it"
            return s
        rc, out = sh([path, "usage", "--json"], timeout=30)
        try:
            s["signed_in"] = json.loads(out).get("status") == "SUCCESS"
        except ValueError:
            s["signed_in"] = False
    return s


class Job:
    """A fixed command, in a pseudo-terminal on macOS/Linux so CLIs print their interactive
    sign-in prompts; with plain pipes and no console window on Windows."""
    def __init__(self, kind, cli, argv):
        self.id = secrets.token_hex(4)
        self.kind, self.cli, self.argv = kind, cli, argv
        self.out, self.done, self.rc, self.started = "", False, None, time.time()
        env = dict(os.environ, BROWSER="echo", TERM="dumb", NO_COLOR="1")
        if IS_WIN:
            self.master = None
            self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.STDOUT, env=env, cwd=str(Path.home()),
                                         creationflags=0x08000000)  # CREATE_NO_WINDOW
            threading.Thread(target=self._read_pipe, daemon=True).start()
        else:
            master, slave = pty.openpty()
            self.proc = subprocess.Popen(argv, stdin=slave, stdout=slave, stderr=slave, env=env,
                                         start_new_session=True, cwd=str(Path.home()))
            os.close(slave)
            self.master = master
            threading.Thread(target=self._read, daemon=True).start()

    def _add(self, data):
        self.out = (self.out + ANSI.sub("", data.decode("utf-8", "replace")))[-20000:]

    def _read_pipe(self):
        fd = self.proc.stdout.fileno()
        while True:
            data = os.read(fd, 4096)
            if not data:
                break
            self._add(data)
        self.rc = self.proc.wait()
        self.done = True

    def _read(self):
        while True:
            r, _, _ = select.select([self.master], [], [], 0.5)
            if r:
                try:
                    data = os.read(self.master, 4096)
                except OSError:
                    data = b""
                if not data:
                    break
                self._add(data)
            elif self.proc.poll() is not None:
                break
        self.rc = self.proc.wait()
        self.done = True

    def send(self, text):
        if self.done:
            return
        if IS_WIN:
            self.proc.stdin.write((text.strip() + "\r\n").encode())
            self.proc.stdin.flush()
        else:
            os.write(self.master, (text.strip() + "\r").encode())

    def stop(self):
        if self.done:
            return
        try:
            if IS_WIN:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.proc.pid)], capture_output=True)
            else:
                os.killpg(self.proc.pid, signal.SIGTERM)
        except OSError:
            pass

    def view(self):
        urls = list(dict.fromkeys(u.rstrip(").,") for u in URL.findall(self.out)))
        codes = DEVICE_CODE.findall(self.out)
        tail = self.out[-400:].lower()
        wants_input = (not self.done) and any(w in tail for w in ("paste", "enter the code", "authorization code",
                                                                    "enter code", "code:"))
        return {"id": self.id, "kind": self.kind, "cli": self.cli, "done": self.done, "rc": self.rc,
                "urls": urls[-3:], "code": codes[-1] if codes and CLIS[self.cli]["flow"] == "device" else None,
                "wants_input": wants_input and CLIS[self.cli]["flow"] == "paste",
                "log": self.out[-4000:], "seconds": int(time.time() - self.started)}


class State:
    def __init__(self, minutes):
        self.token = secrets.token_urlsafe(24)
        self.status = {c: {"cli": c, "name": CLIS[c]["name"], "checking": True} for c in CLIS}
        self.jobs = {}
        self.deadline = time.time() + minutes * 60
        self.tunnel_url = None
        self.lock = threading.Lock()

    def refresh(self, cli=None):
        def work(c):
            s = status_one(c)
            with self.lock:
                self.status[c] = s
        for c in ([cli] if cli else list(CLIS)):
            with self.lock:
                self.status[c] = dict(self.status.get(c, {}), checking=True)
            threading.Thread(target=work, args=(c,), daemon=True).start()

    def start(self, kind, cli):
        if cli not in CLIS:
            raise ValueError("unknown cli")
        for j in self.jobs.values():
            if j.cli == cli and not j.done:
                return j  # one job per CLI at a time
        shell = (lambda c: ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", c]) \
            if IS_WIN else (lambda c: ["/bin/bash", "-lc", c])
        if kind == "install":
            argv = shell(CLIS[cli]["install"])
        elif kind == "update":
            where = str(usage.find_bin(cli) or "").replace("\\", "/").lower()
            if cli == "codex" and ("programs/openai/codex" in where or "/applications/" in where):
                # Bundled with the Codex desktop app: npm would install a second, separate copy.
                msg = ("This Codex came with the Codex desktop app (" + where + "). "
                       "Update the app itself; it updates this CLI too.")
                argv = [sys.executable, "-c", "import sys;print(sys.argv[1]);sys.exit(3)", msg]
            elif "update" in CLIS[cli]:
                argv = [usage.find_bin(cli)] + CLIS[cli]["update"]
            else:
                argv = shell(CLIS[cli]["update_shell"])
        elif kind == "login":
            argv = [usage.find_bin(cli)] + CLIS[cli]["login"]
        elif kind == "test":
            argv = [sys.executable, str(Path(__file__).resolve().parent / "usage.py"), cli]
        else:
            raise ValueError("unknown action")
        j = Job(kind, cli, argv)
        self.jobs[j.id] = j
        def after():
            while not j.done:
                time.sleep(1)
            if IS_WIN:  # pick up folders the installer just added to the saved PATH
                cur = os.environ.get("PATH", "").split(";")
                os.environ["PATH"] = ";".join(cur + [d for d in usage._saved_path() if d not in cur])
            self.refresh(cli)
        threading.Thread(target=after, daemon=True).start()
        return j


STATE = None
SERVER = None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # keep codes and tokens out of logs
        pass

    def _authed(self):
        q = parse_qs(urlparse(self.path).query)
        return secrets.compare_digest(q.get("t", [""])[0], STATE.token) or \
            secrets.compare_digest(self.headers.get("X-Token", ""), STATE.token)

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self._authed():
            return self._send(403, "Open the full link, including ?t=...", "text/plain")
        path = urlparse(self.path).path
        if path == "/":
            return self._send(200, PAGE, "text/html")
        if path == "/api/state":
            with STATE.lock:
                st = list(STATE.status.values())
            return self._send(200, json.dumps({
                "clis": st, "info": {c: {"install": CLIS[c]["install"], "tip": CLIS[c]["tip"],
                                         "flow": CLIS[c]["flow"], "vendor": CLIS[c]["vendor"]} for c in CLIS},
                "jobs": [j.view() for j in STATE.jobs.values()],
                "minutes_left": max(0, int((STATE.deadline - time.time()) / 60)),
                "host": platform.node()}))
        return self._send(404, "{}")

    def do_POST(self):
        if not self._authed():
            return self._send(403, "{}")
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            body = {}
        parts = urlparse(self.path).path.strip("/").split("/")
        try:
            if parts[:2] == ["api", "refresh"]:
                STATE.refresh()
                return self._send(200, "{}")
            if parts[:2] == ["api", "stop"]:
                self._send(200, "{}")
                threading.Thread(target=shutdown, daemon=True).start()
                return
            if len(parts) == 3 and parts[:1] == ["api"] and parts[1] in ("install", "update", "login", "test"):
                return self._send(200, json.dumps(STATE.start(parts[1], parts[2]).view()))
            if len(parts) == 4 and parts[:2] == ["api", "job"] and parts[3] in ("input", "cancel"):
                j = STATE.jobs.get(parts[2])
                if not j:
                    return self._send(404, "{}")
                if parts[3] == "input":
                    j.send(str(body.get("text", ""))[:4000])
                else:
                    j.stop()
                return self._send(200, json.dumps(j.view()))
        except ValueError as e:
            return self._send(400, json.dumps({"error": str(e)}))
        return self._send(404, "{}")


TUNNEL = None
TS_PORT = int(os.environ.get("QUOTAMAXXER_TS_PORT", "8765"))


def start_tunnel(kind, port, email):
    global TUNNEL
    if kind == "cloudflare":
        cf = usage.find_bin("cloudflared")
        cmd = [cf, "tunnel", "--no-autoupdate", "--url", "http://127.0.0.1:%d" % port]
        if email:
            cmd += ["--allowed-mail", email]
        log_path = Path(usage.PROBE_DIR).parent / "cloudflared.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log = open(log_path, "w")
        TUNNEL = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, start_new_session=not IS_WIN)
        end = time.time() + 40
        while time.time() < end:
            time.sleep(1)
            text = log_path.read_text()
            m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", text)
            if m:
                def watch():
                    rc = TUNNEL.wait()
                    print(json.dumps({"tunnel_stopped": True, "exit_code": rc, "log": str(log_path)}), flush=True)
                threading.Thread(target=watch, daemon=True).start()
                return m.group(0)
            if "allowed-mail" in text and ("unknown" in text.lower() or "not defined" in text.lower()):
                raise SystemExit("This cloudflared is too old for --allowed-mail; upgrade it or drop --email.")
            if TUNNEL.poll() is not None:
                break
        raise SystemExit("cloudflared did not print a trycloudflare.com URL; see %s" % log_path)
    if kind == "tailscale":
        ts = usage.find_bin("tailscale")
        # Plain HTTP inside the tailnet: WireGuard already encrypts it, and unlike --https it needs
        # no tailnet-wide HTTPS approval. Reachable only from the user's own Tailscale devices.
        p = subprocess.run([ts, "serve", "--bg", "--http=%d" % TS_PORT, "http://127.0.0.1:%d" % port],
                           capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
        if p.returncode != 0:
            raise SystemExit("tailscale serve failed: " + (p.stdout + p.stderr).strip())
        dns = json.loads(subprocess.run([ts, "status", "--json"], capture_output=True, text=True).stdout)
        return "http://%s:%d" % (dns["Self"]["DNSName"].rstrip("."), TS_PORT)
    return None


def shutdown():
    for j in list(STATE.jobs.values()):
        j.stop()
    if TUNNEL and TUNNEL.poll() is None:
        TUNNEL.terminate() if IS_WIN else os.killpg(TUNNEL.pid, signal.SIGTERM)
    if ARGS.get("tunnel") == "tailscale":
        subprocess.run([usage.find_bin("tailscale"), "serve", "--http=%d" % TS_PORT, "off"], capture_output=True)
    print("QuotaMaxxer setup stopped.", flush=True)
    SERVER.shutdown()


ARGS = {}


def main():
    global STATE, SERVER
    a = sys.argv[1:]
    if not a or a[0] == "doctor":
        print(json.dumps([status_one(c) for c in CLIS], indent=1))
        return
    if a[0] != "web":
        raise SystemExit(__doc__)
    opt = lambda k, d=None: a[a.index(k) + 1] if k in a else d
    ARGS.update(tunnel=opt("--tunnel", "none"), email=opt("--email"))
    STATE = State(int(opt("--minutes", "30")))
    SERVER = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = SERVER.server_address[1]
    STATE.refresh()
    base = start_tunnel(ARGS["tunnel"], port, ARGS["email"]) or "http://127.0.0.1:%d" % port
    STATE.tunnel_url = base
    print(json.dumps({"url": "%s/?t=%s" % (base, STATE.token), "local": "http://127.0.0.1:%d/?t=%s" % (port, STATE.token),
                      "tunnel": ARGS["tunnel"], "email_gate": bool(ARGS["email"]) and ARGS["tunnel"] == "cloudflare",
                      "stops_in_minutes": int(opt("--minutes", "30"))}), flush=True)
    timer = threading.Timer(max(1, STATE.deadline - time.time()), shutdown)
    timer.daemon = True  # Stop button must end the process, not wait for the auto-stop timer
    timer.start()
    SERVER.serve_forever()
    timer.cancel()


PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex"><title>QuotaMaxxer setup</title>
<style>
:root{--paper:#f6f7f5;--ink:#1d1f22;--muted:#61666d;--sticker:#ffdc2e;--red:#c4261a;--ok:#1f7a3a;--rule:#d4d7d9}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);font:17px/1.5 "Barlow","Helvetica Neue",Arial,sans-serif}
.wrap{max-width:760px;margin:0 auto;padding:18px 18px 60px}
header{display:flex;justify-content:space-between;align-items:baseline;gap:12px;flex-wrap:wrap}
h1{font:800 30px/1 "Barlow Condensed","Arial Narrow",sans-serif;margin:8px 0 4px}
.sub{color:var(--muted);font-size:15px;margin:0 0 18px}
.card{background:#fff;border:2px solid var(--ink);border-radius:3px;padding:14px 16px;margin:14px 0}
.top{display:flex;justify-content:space-between;align-items:center;gap:10px}
.name{font:800 24px/1.1 "Barlow Condensed","Arial Narrow",sans-serif}
.vendor{color:var(--muted);font-size:14px}
.chip{display:inline-block;font-size:14px;font-weight:600;padding:3px 8px;border-radius:2px;margin:6px 6px 0 0;background:#eceeef}
.chip.ok{background:#dff1e4;color:var(--ok)}.chip.no{background:#fbe3e1;color:var(--red)}
.btns{display:flex;flex-wrap:wrap;gap:8px;margin-top:12px}
button{font:600 16px "Barlow Condensed","Arial Narrow",sans-serif;padding:9px 14px;border:2px solid var(--ink);background:#fff;border-radius:2px;cursor:pointer}
button.primary{background:var(--ink);color:#fff}button:disabled{opacity:.45;cursor:default}
button:focus-visible,a:focus-visible,input:focus-visible{outline:3px solid var(--ink);outline-offset:2px}
.job{margin-top:12px;background:var(--sticker);padding:12px 14px;border-radius:2px}
.job .what{font-weight:600}
.code{font:800 40px/1.1 "Barlow Condensed","Arial Narrow",sans-serif;letter-spacing:.04em;margin:6px 0;user-select:all;-webkit-user-select:all}
.coderow{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.go{display:inline-block;background:var(--ink);color:#fff;text-decoration:none;font-weight:600;padding:10px 14px;margin:6px 0;border-radius:2px;word-break:break-all}
.paste{display:flex;gap:8px;margin-top:8px}.paste input{flex:1;min-width:0;font:16px monospace;padding:9px;border:2px solid var(--ink);border-radius:2px}
details{margin-top:8px}pre{white-space:pre-wrap;word-break:break-word;font-size:12px;background:#fff;padding:8px;max-height:220px;overflow:auto;margin:6px 0 0}
.tip{font-size:14px;margin-top:6px}.cmd{font:13px monospace;color:var(--muted);margin-top:6px;word-break:break-all}
footer{margin-top:24px;font-size:14px;color:var(--muted);display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap}
.stopped{text-align:center;padding:60px 0}
</style></head><body><div class="wrap" id="app">
<header><div><h1>QuotaMaxxer setup</h1><p class="sub" id="sub">Checking the CLIs on this machine…</p></div>
<button id="refresh">Check again</button></header>
<div id="cards"></div>
<footer><span id="left"></span><button id="stop">Stop setup page</button></footer>
</div>
<script>
const T=new URLSearchParams(location.search).get('t')||sessionStorage.getItem('qmt');sessionStorage.setItem('qmt',T);history.replaceState(null,'',location.pathname);
let last=null, openLogs=new Set();
const api=(p,b)=>fetch(p,{method:b===undefined?'GET':'POST',headers:{'X-Token':T,'Content-Type':'application/json'},body:b===undefined?undefined:JSON.stringify(b)}).then(r=>r.json());
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let confirmInstall=null, drafts={}, copied=null;
function copyText(s){
  // navigator.clipboard needs https or localhost; a tailnet http page gets the older copy path.
  let ok=false;
  const ta=document.createElement('textarea');ta.value=s;ta.setAttribute('readonly','');
  ta.style.cssText='position:fixed;top:0;left:0;opacity:0';document.body.appendChild(ta);
  ta.select();ta.setSelectionRange(0,s.length);
  try{ok=document.execCommand('copy')}catch(e){}
  ta.remove();
  if(!ok&&navigator.clipboard&&window.isSecureContext){navigator.clipboard.writeText(s).catch(()=>{});ok=true}
  return ok}
function jobFor(cli,jobs){const js=jobs.filter(j=>j.cli===cli);return js[js.length-1]}
function jobHtml(j,info){
  const label={install:'Installing',update:'Updating',login:'Signing in',test:'Reading usage'}[j.kind];
  const fin={install:'Installed',update:'Update finished',login:'Sign-in finished',test:'Usage read'}[j.kind];
  let h=`<div class="job" data-job="${j.id}"><div class="what">${j.done?(j.rc===0?fin:label+' stopped (exit '+esc(j.rc)+')'):label+'… '+j.seconds+'s'}</div>`;
  if(j.kind==='login'&&!j.done){
    if(j.code) h+=`<div>Your code:</div><div class="coderow"><div class="code">${esc(j.code)}</div><button data-copy="${esc(j.code)}">${copied===j.code?'Copied':'Copy code'}</button></div>`;
    if(j.urls.length) h+=`<div><a class="go" href="${esc(j.urls[j.urls.length-1])}" target="_blank" rel="noopener noreferrer" ${j.code?`data-copy="${esc(j.code)}"`:''}>${j.code?'Copy code and open the sign-in page':'Open the sign-in page'}</a></div>`;
    if(j.code) h+=`<div class="tip">Paste the code on that page.</div>`;
    if(j.wants_input) h+=`<div class="paste"><input id="in-${j.id}" autocomplete="off" autocapitalize="off" spellcheck="false" placeholder="Paste the code from the sign-in page" value="${esc(drafts[j.id]||'')}"><button class="primary" data-send="${j.id}">Send</button></div>`;
    h+=`<div class="tip">${esc(info.tip)}</div>`;
  }
  if(j.kind==='test'&&j.done){try{const d=JSON.parse(j.log.slice(j.log.indexOf('[')))[0];h+=d.ok?'<div>'+d.windows.map(w=>esc(w.name)+': '+esc(100-w.used_pct)+'% left'+(w.resets?' (resets '+esc(w.resets)+')':'')).join('<br>')+'</div>':'<div>'+esc(d.error)+'</div>'}catch(e){}}
  if(!j.done) h+=`<div class="btns"><button data-cancel="${j.id}">Cancel</button></div>`;
  h+=`<details data-log="${j.id}" ${openLogs.has(j.id)?'open':''}><summary>Output</summary><pre>${esc(j.log)}</pre></details></div>`;
  return h}
function render(s){
  last=s;
  document.querySelectorAll('details[data-log]').forEach(d=>d.open?openLogs.add(d.dataset.log):openLogs.delete(d.dataset.log));
  document.getElementById('sub').textContent='Machine: '+s.host+'. Install and sign in each CLI you pay for, then test it.';
  document.getElementById('left').textContent='This page stops itself in '+s.minutes_left+' min.';
  const focused=document.activeElement&&document.activeElement.id;
  document.querySelectorAll('input[id^="in-"]').forEach(i=>drafts[i.id.slice(3)]=i.value);
  document.getElementById('cards').innerHTML=s.clis.map(c=>{
    const info=s.info[c.cli], j=jobFor(c.cli,s.jobs), busy=j&&!j.done;
    let chips=c.checking?'<span class="chip">Checking…</span>':
      (c.installed?`<span class="chip ok">Installed ${esc(c.version||'')}</span>`:'<span class="chip no">Not installed</span>')+
      (c.installed?(c.signed_in?`<span class="chip ok">Signed in${c.detail&&c.cli==='claude'?' ('+esc(c.detail)+')':''}</span>`:(c.detail&&c.detail.startsWith('too old')?`<span class="chip no">${esc(c.detail)}</span>`:'<span class="chip no">Not signed in</span>')):'');
    let btns='';
    if(confirmInstall===c.cli) btns=`<div class="cmd">Runs: ${esc(info.install)}</div><div class="btns"><button class="primary" data-act="install" data-cli="${c.cli}">Run installer</button><button data-unconfirm>Cancel</button></div>`;
    else btns=`<div class="btns">${!c.installed?`<button class="primary" data-ask="${c.cli}" ${busy?'disabled':''}>Install</button>`:''}${c.installed?`<button ${c.signed_in?'':'class="primary"'} data-act="login" data-cli="${c.cli}" ${busy?'disabled':''}>${c.signed_in?'Sign in again':'Sign in'}</button><button data-act="test" data-cli="${c.cli}" ${busy||!c.signed_in?'disabled':''}>Test usage</button><button data-act="update" data-cli="${c.cli}" ${busy?'disabled':''}>Update</button>`:''}</div>`;
    return `<div class="card"><div class="top"><div><div class="name">${esc(c.name)}</div><div class="vendor">${esc(info.vendor)}, ${info.flow==='device'?'device-code sign-in':'paste-code sign-in'}</div></div></div><div>${chips}</div>${btns}${j?jobHtml(j,info):''}</div>`}).join('');
  if(focused&&document.getElementById(focused)){const el=document.getElementById(focused);el.focus();el.setSelectionRange(el.value.length,el.value.length)}
}
async function tick(){try{render(await api('api/state'))}catch(e){document.getElementById('app').innerHTML='<div class="stopped"><h1>Setup page stopped</h1><p>Start it again with setup.py web.</p></div>';return}setTimeout(tick,2000)}
document.addEventListener('click',async e=>{const t=e.target;
  if(t.dataset.copy){const ok=copyText(t.dataset.copy);if(t.tagName==='BUTTON'){copied=ok?t.dataset.copy:null;t.textContent=ok?'Copied':'Press and hold the code to copy';}return}
  if(t.id==='refresh'){await api('api/refresh',{});return}
  if(t.id==='stop'){if(confirm('Stop the setup page and its tunnel?')){await api('api/stop',{});}return}
  if(t.dataset.ask){confirmInstall=t.dataset.ask;if(last)render(last);return}
  if(t.dataset.unconfirm!==undefined){confirmInstall=null;if(last)render(last);return}
  if(t.dataset.act){confirmInstall=null;t.disabled=true;await api('api/'+t.dataset.act+'/'+t.dataset.cli,{});return}
  if(t.dataset.send){const i=document.getElementById('in-'+t.dataset.send);if(i&&i.value.trim()){await api('api/job/'+t.dataset.send+'/input',{text:i.value});i.value='';drafts[t.dataset.send]=''}return}
  if(t.dataset.cancel){await api('api/job/'+t.dataset.cancel+'/cancel',{});return}
});
document.addEventListener('keydown',e=>{if(e.key==='Enter'&&e.target.id&&e.target.id.startsWith('in-'))document.querySelector('[data-send="'+e.target.id.slice(3)+'"]').click()});
tick();
</script></body></html>"""

if __name__ == "__main__":
    main()
