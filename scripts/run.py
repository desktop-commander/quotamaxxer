#!/usr/bin/env python3
"""Run one task on one CLI subagent, headless, and append one row to ledger/runs.jsonl.

run.py <cli> <task_id> [--model M] [--rep N] [--note TEXT] [--no-usage]

Task: tasks/<task_id>/task.json
  {"id", "category", "prompt", "fixture": "<dir under fixtures/> or null",
   "check": "shell command run in the work dir; exit 0 = pass" or null,
   "timeout_s": 900}
Each run gets a fresh copy of the fixture in runs/<run_id>/work (never a real repo).
Usage is snapshotted before and after with usage.py for that CLI only.
"""
import json, shutil, subprocess, sys, time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import usage  # noqa: E402

LAB = Path(__file__).resolve().parent.parent / "lab"
BIN = usage.BIN
# Pin vendor-native models: grok and agy can also run third-party (Claude/GPT) models.
DEFAULT_MODEL = {"claude": None, "codex": None, "grok": "grok-4.7", "agy": "Gemini 4 Neon (Medium)"}


def build_cmd(cli, prompt, work, model):
    if cli == "claude":
        settings = json.dumps({"sandbox": {"enabled": True, "autoAllowBashIfSandboxed": True}})
        cmd = [BIN["claude"], "-p", prompt, "--output-format", "json",
               "--permission-mode", "acceptEdits", "--settings", settings,
               "--strict-mcp-config"]
    elif cli == "codex":
        cmd = [BIN["codex"], "exec", "--json", "--skip-git-repo-check",
               "--sandbox", "workspace-write", "-c", 'approval_policy="never"',
               "-C", str(work), prompt]
    elif cli == "grok":
        cmd = [BIN["grok"], "-p", prompt, "--output-format", "json", "--cwd", str(work),
               "--sandbox", "enabled", "--permission-mode", "bypassPermissions", "--no-memory"]
    elif cli == "agy":
        cmd = [BIN["agy"], "-p", prompt, "--output-format", "json", "--sandbox",
               "--dangerously-skip-permissions", "--no-server"]
    else:
        raise SystemExit("unknown cli " + cli)
    if model:
        cmd += ["-m" if cli in ("codex", "grok") else "--model", model]
    return cmd


def parse_metrics(cli, stdout):
    """Best-effort token/cost extraction. Missing fields stay None, never guessed."""
    m = {"input_tokens": None, "output_tokens": None, "cached_input_tokens": None,
         "cost_usd": None, "model": None, "final_text": None, "is_error": None}
    try:
        if cli == "claude":
            d = json.loads(stdout)
            u = d.get("usage") or {}
            m.update(input_tokens=u.get("input_tokens"), output_tokens=u.get("output_tokens"),
                     cached_input_tokens=u.get("cache_read_input_tokens"),
                     cost_usd=d.get("total_cost_usd"), final_text=d.get("result"),
                     is_error=d.get("is_error"),
                     model=",".join((d.get("modelUsage") or {}).keys()) or None)
        elif cli == "codex":
            tin = tout = tcache = 0
            seen = False
            for line in stdout.splitlines():
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if ev.get("type") == "turn.completed":
                    u = ev.get("usage") or {}
                    tin += u.get("input_tokens") or 0
                    tout += (u.get("output_tokens") or 0) + (u.get("reasoning_output_tokens") or 0)
                    tcache += u.get("cached_input_tokens") or 0
                    seen = True
                item = ev.get("item") or {}
                if item.get("type") == "agent_message":
                    m["final_text"] = item.get("text")
                if ev.get("type") in ("turn.failed", "error"):
                    m["is_error"] = True
            if seen:
                m.update(input_tokens=tin, output_tokens=tout, cached_input_tokens=tcache)
                if m["is_error"] is None:
                    m["is_error"] = False
        elif cli == "grok":
            d = json.loads(stdout)
            u = d.get("usage") or {}
            m.update(input_tokens=u.get("input_tokens"), output_tokens=u.get("output_tokens"),
                     cached_input_tokens=u.get("cached_input_tokens") or u.get("cache_read_input_tokens"),
                     cost_usd=d.get("total_cost_usd") or d.get("cost_usd"),
                     final_text=d.get("result") or d.get("text") or d.get("response"),
                     is_error=d.get("is_error"), model=d.get("model"))
        elif cli == "agy":
            d = json.loads(stdout)
            u = d.get("usage") or {}
            m.update(input_tokens=u.get("input_tokens"),
                     output_tokens=(u.get("output_tokens") or 0) + (u.get("thinking_tokens") or 0),
                     cached_input_tokens=u.get("cache_read_tokens"), final_text=d.get("response"),
                     is_error=d.get("status") != "SUCCESS")
    except Exception as e:
        m["parse_error"] = "%s: %s" % (type(e).__name__, e)
    return m


def window_delta(before, after):
    """used_pct change per window name; None when either side is missing or a reset happened."""
    if not (before.get("ok") and after.get("ok")):
        return None
    b = {w["name"]: w for w in before["windows"]}
    out = {}
    for w in after["windows"]:
        if w["name"] in b and b[w["name"]]["used_pct"] is not None and w["used_pct"] is not None:
            # A reset shows as usage going down. (Reset timestamps are not reliable: agy
            # reports now+window while a window is unused, so it moves on every probe.)
            d = round(w["used_pct"] - b[w["name"]]["used_pct"], 2)
            out[w["name"]] = None if d < 0 else d
    return out


def main():
    a = sys.argv[1:]
    if len(a) < 2:
        raise SystemExit(__doc__)
    cli, task_id = a[0], a[1]
    opt = lambda k, d=None: a[a.index(k) + 1] if k in a else d
    model = opt("--model", DEFAULT_MODEL.get(cli))
    rep = int(opt("--rep", "1"))
    task = json.loads((LAB / "tasks" / task_id / "task.json").read_text())

    run_id = "%s-%s-%s-r%d" % (datetime.now().strftime("%Y%m%d-%H%M%S"), cli, task_id, rep)
    rdir = LAB / "runs" / run_id
    work = rdir / "work"
    if task.get("fixture"):
        shutil.copytree(LAB / "fixtures" / task["fixture"], work)
    else:
        work.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=work)
    subprocess.run(["git", "add", "-A"], cwd=work)
    subprocess.run(["git", "-c", "user.email=lab@local", "-c", "user.name=lab", "commit", "-qm",
                    "fixture", "--allow-empty"], cwd=work)

    no_usage = "--no-usage" in a
    before = None if no_usage else usage.PROBES[cli]()
    prompt = task["prompt"].replace("{TODAY}", datetime.now().strftime("%Y-%m-%d"))
    cmd = build_cmd(cli, prompt, work, model)
    t0 = time.time()
    try:
        p = subprocess.run(cmd, cwd=work, capture_output=True, text=True,
                           timeout=task.get("timeout_s", 900), stdin=subprocess.DEVNULL)
        rc, out, err, timed_out = p.returncode, p.stdout, p.stderr, False
    except subprocess.TimeoutExpired as e:
        rc, out, err, timed_out = None, e.stdout or "", e.stderr or "", True
        out = out.decode() if isinstance(out, bytes) else out
        err = err.decode() if isinstance(err, bytes) else err
    wall = round(time.time() - t0, 2)
    after = None if no_usage else usage.PROBES[cli]()
    (rdir / "stdout.txt").write_text(out)
    (rdir / "stderr.txt").write_text(err)

    check_pass = None
    if task.get("check"):
        check_cmd = task["check"].replace("{TASK_DIR}", str(LAB / "tasks" / task_id))
        c = subprocess.run(check_cmd, shell=True, cwd=work, capture_output=True, text=True, timeout=300)
        check_pass = c.returncode == 0
        (rdir / "check.txt").write_text(c.stdout + c.stderr)
    diff = subprocess.run(["git", "diff", "--stat", "HEAD"], cwd=work, capture_output=True, text=True).stdout
    subprocess.run(["git", "add", "-A"], cwd=work)
    patch = subprocess.run(["git", "diff", "--cached", "HEAD"], cwd=work, capture_output=True, text=True).stdout
    (rdir / "changes.patch").write_text(patch)

    row = {"run_id": run_id, "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "cli": cli, "cli_version": subprocess.run([BIN[cli], "--version"], capture_output=True,
                                                      text=True).stdout.strip()[:80],
           "model_requested": model, "task": task_id, "category": task.get("category"), "rep": rep,
           "note": opt("--note"), "exit_code": rc, "timed_out": timed_out, "wall_s": wall,
           "check_pass": check_pass, "files_changed": diff.strip().splitlines()[-1] if diff.strip() else "",
           "usage_before": before, "usage_after": after,
           "usage_delta": None if no_usage else window_delta(before, after),
           "quality_judge": None}
    row.update(parse_metrics(cli, out))
    (rdir / "row.json").write_text(json.dumps(row, indent=1))
    (LAB / "ledger").mkdir(exist_ok=True)
    with open(LAB / "ledger" / "runs.jsonl", "a") as f:
        f.write(json.dumps(row) + "\n")
    print(json.dumps({k: row[k] for k in ("run_id", "exit_code", "wall_s", "check_pass", "usage_delta",
                                          "input_tokens", "output_tokens", "is_error")}, indent=1))


if __name__ == "__main__":
    main()
