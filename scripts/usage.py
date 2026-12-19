#!/usr/bin/env python3
"""QuotaMaxxer usage probes. Prints one normalized JSON snapshot per CLI.

usage.py [claude|codex|grok|agy|all] [--log]   (--log appends to snapshots/usage.jsonl)

Each snapshot: {ts, cli, ok, windows:[{name, used_pct, resets}], plan, error, raw_path}
Python 3.9 compatible (system python on the Mac).
"""
import json, os, re, shutil, subprocess, sys, time, uuid
from datetime import datetime, timezone
from pathlib import Path

LAB = Path(__file__).resolve().parent.parent / "lab"
SNAP = LAB / "snapshots"
# Non-interactive shells often miss ~/.local/bin and Homebrew from PATH, so look there too.
_SEARCH = [str(Path.home() / ".local/bin"), str(Path.home() / ".grok/bin"),
           "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin"]
if os.name == "nt":  # per-user Windows installers and apps that don't always update PATH
    _L = os.environ.get("LOCALAPPDATA", "")
    _SEARCH += [os.path.join(_L, "agy", "bin"), os.path.join(_L, "Programs", "OpenAI", "Codex", "bin"),
                os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Tailscale"),
                os.path.join(os.environ.get("APPDATA", ""), "npm")]


def _saved_path():
    """Windows: PATH as saved now in the registry. An installer that ran after this process
    started (e.g. from the setup page) adds its folder there, not to our inherited PATH."""
    if os.name != "nt":
        return []
    import winreg
    dirs = []
    for root, key in ((winreg.HKEY_CURRENT_USER, "Environment"),
                      (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment")):
        try:
            with winreg.OpenKey(root, key) as k:
                dirs += os.path.expandvars(winreg.QueryValueEx(k, "Path")[0]).split(";")
        except OSError:
            pass
    return [d for d in dirs if d]


def find_bin(name):
    """Env override QUOTAMAXXER_<NAME>_BIN, then PATH, then common install folders."""
    env = os.environ.get("QUOTAMAXXER_%s_BIN" % name.upper())
    if env:
        return env
    found = shutil.which(name)
    if found:
        return found
    for d in _SEARCH + _saved_path():
        p = shutil.which(name, path=d)  # handles .exe/.cmd on Windows
        if p:
            return p
    return name  # let the call fail with a clear "not found"


TMUX = find_bin("tmux")
BIN = {c: find_bin(c) for c in ("claude", "codex", "grok", "agy")}
# Empty folder the interactive probes start in (Claude asks once whether to trust it).
PROBE_DIR = os.environ.get("QUOTAMAXXER_PROBE_DIR", str(Path.home() / ".cache/quotamaxxer/probe"))


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def snap(cli, ok, windows=None, plan=None, error=None, raw=None):
    raw_path = None
    if raw:
        SNAP.mkdir(exist_ok=True)
        raw_path = str(SNAP / ("raw-%s-%s.txt" % (cli, datetime.now().strftime("%Y%m%d-%H%M%S"))))
        Path(raw_path).write_text(raw)
    return {"ts": now(), "cli": cli, "ok": ok, "plan": plan,
            "windows": windows or [], "error": error, "raw_path": raw_path}


def run(cmd, timeout=30):
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    return p.returncode, p.stdout, p.stderr


def tmux_screen(cmd, keys, pattern, boot_wait=6, timeout=20, escapes=1):
    """Start an interactive CLI in a detached tmux session, send a slash command,
    poll the screen until `pattern` matches, then kill the session."""
    os.makedirs(PROBE_DIR, exist_ok=True)
    name = "quotamaxxer-" + uuid.uuid4().hex[:6]
    subprocess.run([TMUX, "new-session", "-d", "-s", name, "-x", "160", "-y", "50",
                    "-c", PROBE_DIR, cmd], check=True)
    try:
        time.sleep(boot_wait)
        first = subprocess.run([TMUX, "capture-pane", "-p", "-t", name], capture_output=True, text=True).stdout
        if re.search(r"(?i)trust this folder", first):
            # Claude's first-run folder check, for the empty probe folder this script created.
            # Options are "No, exit" (selected) then "Yes, I trust this folder"; Esc would exit.
            subprocess.run([TMUX, "send-keys", "-t", name, "Down"])
            time.sleep(0.5)
            subprocess.run([TMUX, "send-keys", "-t", name, "Enter"])
            time.sleep(boot_wait)
        for _ in range(escapes):  # dismiss splash/recap/feature popups (Esc = decline)
            subprocess.run([TMUX, "send-keys", "-t", name, "Escape"])
            time.sleep(1.5)
        subprocess.run([TMUX, "send-keys", "-t", name, keys])
        time.sleep(1)
        subprocess.run([TMUX, "send-keys", "-t", name, "Enter"])
        screen = ""
        end = time.time() + timeout
        while time.time() < end:
            time.sleep(1.5)
            screen = subprocess.run([TMUX, "capture-pane", "-p", "-t", name],
                                    capture_output=True, text=True).stdout
            if re.search(pattern, screen):
                break
        return screen
    finally:
        subprocess.run([TMUX, "kill-session", "-t", name], capture_output=True)


def probe_grok():
    rc, out, err = run([BIN["grok"], "usage", "--json"])
    if rc != 0:
        return snap("grok", False, error=(err or out).strip()[:300])
    d = json.loads(out)
    return snap("grok", d.get("status") == "ok", plan=d.get("plan"),
                windows=[{"name": d.get("period") or "plan", "used_pct": d.get("usedPercent"),
                          "resets": d.get("resetsAt")}])


def probe_agy():
    rc, out, err = run([BIN["agy"], "usage", "--json"])
    if rc != 0:
        return snap("agy", False, error=(err or out).strip()[:300])
    d = json.loads(out)
    wins = []
    for g in (d.get("command") or {}).get("data", {}).get("groups", []):
        for b in g.get("buckets", []):
            rf = b.get("remaining_fraction")
            wins.append({"name": "%s/%s" % (g.get("name"), b.get("window")),
                         "used_pct": None if rf is None else round((1 - rf) * 100, 2),
                         "resets": b.get("reset_time")})
    return snap("agy", d.get("status") == "SUCCESS", windows=wins)


def probe_codex_screen():
    screen = tmux_screen(BIN["codex"], "/status", r"Weekly limit:.*left")
    wins = []
    for name, pct, reset in re.findall(r"(5h limit|Weekly limit):.*?(\d+)% left \(resets ([^)]+)\)", screen):
        wins.append({"name": "5h" if name.startswith("5h") else "weekly",
                     "used_pct": 100 - int(pct), "resets": reset})
    model = re.search(r"Model:\s+(.+)", screen)
    if not wins:
        return snap("codex", False, error="no limits found on /status screen", raw=screen)
    s = snap("codex", True, windows=wins)
    s["model"] = model.group(1).strip() if model else None
    return s


def probe_codex():
    """Prefer the installed Codex app-server protocol over terminal scraping."""
    messages = [
        {"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "quotamaxxer", "version": "1.0"}}},
        {"method": "initialized"},
        {"id": 2, "method": "account/rateLimits/read"},
    ]
    try:
        # Keep stdin open until the reply arrives; EOF can stop the server early.
        import threading
        import queue
        proc = subprocess.Popen([BIN["codex"], "app-server"], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        try:
            replies = queue.Queue()
            def reader():
                for line in proc.stdout:
                    try:
                        replies.put(json.loads(line))
                    except ValueError:
                        continue
                replies.put(None)
            threading.Thread(target=reader, daemon=True).start()
            for msg in messages:
                proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()
            deadline = time.monotonic() + 20
            while True:
                reply = replies.get(timeout=max(0.01, deadline - time.monotonic()))
                if reply is None:
                    raise RuntimeError("app-server closed before quota reply")
                if reply.get("id") == 2:
                    break
                if time.monotonic() >= deadline:
                    raise TimeoutError("quota reply timed out")
            limits = reply.get("result", {}).get("rateLimits") or {}
            wins = []
            for key in ("primary", "secondary"):
                w = limits.get(key) or {}
                pct, mins, reset = w.get("usedPercent"), w.get("windowDurationMins"), w.get("resetsAt")
                if pct is None or mins is None:
                    continue
                name = {300: "5h", 10080: "weekly"}.get(mins, str(mins) + "m")
                wins.append({"name": name, "used_pct": pct,
                             "resets": datetime.fromtimestamp(reset, timezone.utc).isoformat() if reset else None})
            if not wins:
                raise RuntimeError("no structured quota windows")
            result = snap("codex", True, windows=wins, plan=limits.get("planType"))
            result["source"] = "app-server/account/rateLimits/read"
            return result
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
    except Exception as e:
        result = probe_codex_screen()
        result["source"] = "terminal-fallback"
        result["structured_error"] = type(e).__name__ + ": " + str(e)
        return result


def probe_claude():
    rc, out, err = run([BIN["claude"], "auth", "status"])
    try:
        st = json.loads(out)
    except ValueError:
        st = {}
    if not st.get("loggedIn"):
        return snap("claude", False, error="not logged in (claude auth status)")
    screen = tmux_screen(BIN["claude"], "/usage", r"(?s)Current week.*?% used", boot_wait=8, escapes=2)
    wins = []
    # Observed 2026-12-18 (v2.1.345): "Current session" / bar "NN% used" / "Resets 8:10pm (Europe/Riga) · ..."
    lines = [l.strip() for l in screen.splitlines() if l.strip()]
    for i, l in enumerate(lines):
        m = re.search(r"(\d+)%\s*used", l)
        if not m or i == 0:
            continue
        label = lines[i - 1]
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        r = re.match(r"Resets?\s+(.+?)(\s+·.*)?$", nxt)
        name = "session" if "session" in label.lower() else ("weekly" if "week" in label.lower() else label)
        wins.append({"name": name, "label": label, "used_pct": int(m.group(1)),
                     "resets": r.group(1).strip() if r else None})
    if not wins:
        return snap("claude", False, error="no limits found on /usage screen", raw=screen,
                    plan=st.get("subscriptionType"))
    return snap("claude", True, windows=wins, plan=st.get("subscriptionType"), raw=screen)


PROBES = {"claude": probe_claude, "codex": probe_codex, "grok": probe_grok, "agy": probe_agy}


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    which = args[0] if args else "all"
    clis = list(PROBES) if which == "all" else [which]
    out = []
    for c in clis:
        try:
            out.append(PROBES[c]())
        except Exception as e:  # one broken probe must not stop the others
            out.append(snap(c, False, error="%s: %s" % (type(e).__name__, e)))
    if "--log" in sys.argv:
        SNAP.mkdir(exist_ok=True)
        with open(SNAP / "usage.jsonl", "a") as f:
            for s in out:
                f.write(json.dumps(s) + "\n")
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
