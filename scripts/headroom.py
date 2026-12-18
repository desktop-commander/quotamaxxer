#!/usr/bin/env python3
"""Capacity pacing: how much quota will expire unused before each window resets.

headroom.py            # uses the latest snapshot per CLI from snapshots/usage.jsonl
headroom.py --fresh    # probes all CLIs first (~40 s) and logs the snapshot

For each long window (weekly / monthly) it reports:
  left_pct        quota still unused
  hours_to_reset
  on_pace_used    how much would be used by now if spending evenly over the window
  slack           on_pace_used - used  (positive = underused, behind pace)
  burn_needed     left_pct / hours_to_reset (pct per hour needed to use it all)
and whether the short window (5h / session) has headroom (< 80% used).
Ranking (most underused first) = order to prefer among CLIs that are good enough for a task.
"""
import json, re, subprocess, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

LAB = Path(__file__).resolve().parent.parent / "lab"
def _local_zone():
    """This machine's time zone (CLIs print local times). Override with QUOTAMAXXER_TZ."""
    import os
    name = os.environ.get("QUOTAMAXXER_TZ")
    if not name:
        try:
            name = os.path.realpath("/etc/localtime").split("zoneinfo/")[1]
        except IndexError:
            return datetime.now().astimezone().tzinfo
    return ZoneInfo(name)


LOCAL = _local_zone()
MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
SHORT_LIMIT = 80  # skip a CLI whose short window is at or above this


def window_kind(name):
    n = name.lower()
    if "week" in n:
        return "weekly", timedelta(days=7)
    if "5h" in n or "session" in n:
        return "short", timedelta(hours=5)
    if n == "plan":  # grok Free plan: monthly
        return "monthly", timedelta(days=30)
    return None, None


def parse_reset(s, now):
    """Reset strings seen so far: ISO ('2026-12-25T13:42:35Z'), claude ('Dec 22 at 7am (Europe/Riga)',
    '8:10pm (Europe/Riga)'), codex ('23:57 on 24 Dec', '21:52'). Times without a zone are this machine's."""
    if not s:
        return None
    s = s.strip()
    if re.match(r"\d{4}-\d\d-\d\dT", s):
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    s = re.sub(r"\s*\(.*\)$", "", s).lower()
    day = month = None
    m = re.match(r"(\w{3}) (\d+) at (.+)", s)          # claude: dec 22 at 7am
    if m:
        month, day, s = MONTHS[m.group(1)], int(m.group(2)), m.group(3)
    m = re.match(r"(.+) on (\d+) (\w{3})", s)            # codex: 23:57 on 24 dec
    if m:
        s, day, month = m.group(1), int(m.group(2)), MONTHS[m.group(3)]
    m = re.match(r"(\d+)(?::(\d+))?\s*(am|pm)?$", s.strip())
    if not m:
        return None
    hh, mm, ap = int(m.group(1)), int(m.group(2) or 0), m.group(3)
    if ap == "pm" and hh != 12:
        hh += 12
    if ap == "am" and hh == 12:
        hh = 0
    nl = now.astimezone(LOCAL)
    if day is None:  # time only: today, or tomorrow if already passed
        t = nl.replace(hour=hh, minute=mm, second=0, microsecond=0)
        return t if t > nl else t + timedelta(days=1)
    t = nl.replace(month=month, day=day, hour=hh, minute=mm, second=0, microsecond=0)
    return t if t > nl - timedelta(days=1) else t.replace(year=t.year + 1)


def latest_snapshots():
    rows = {}
    for line in (LAB / "snapshots" / "usage.jsonl").read_text().splitlines():
        s = json.loads(line)
        if s.get("ok"):
            rows[s["cli"]] = s
    return rows


def analyse(snaps, now):
    out = []
    for cli, s in snaps.items():
        short_used = None
        for w in s["windows"]:
            kind, _ = window_kind(w["name"])
            if kind == "short" and w["used_pct"] is not None and "claude and gpt" not in w["name"].lower():
                short_used = max(short_used or 0, w["used_pct"])
        for w in s["windows"]:
            kind, length = window_kind(w["name"])
            if kind not in ("weekly", "monthly") or w["used_pct"] is None:
                continue
            if cli == "agy" and "claude and gpt" in w["name"].lower():
                continue  # third-party models inside agy: not the pinned model
            reset = parse_reset(w["resets"], now)
            if not reset:
                continue
            hours = max((reset - now).total_seconds() / 3600, 0.01)
            elapsed = 1 - hours / (length.total_seconds() / 3600)
            on_pace = max(0.0, min(100.0, elapsed * 100))
            left = 100 - w["used_pct"]
            out.append({"cli": cli, "window": w["name"], "used_pct": w["used_pct"], "left_pct": round(left, 1),
                        "reset_local": reset.astimezone(LOCAL).strftime("%a %d %b %H:%M"),
                        "hours_to_reset": round(hours, 1), "on_pace_used": round(on_pace, 1),
                        "slack": round(on_pace - w["used_pct"], 1), "burn_needed_pct_per_h": round(left / hours, 2),
                        "short_window_used": short_used,
                        "available_now": short_used is None or short_used < SHORT_LIMIT,
                        "snapshot_ts": s["ts"]})
    # Prefer available now, then the most quota expiring soonest (burn_needed), then slack.
    out.sort(key=lambda r: (not r["available_now"], -r["burn_needed_pct_per_h"], -r["slack"]))
    return out


def main():
    if "--fresh" in sys.argv:
        subprocess.run([sys.executable, str(LAB / "scripts" / "usage.py"), "all", "--log"],
                       capture_output=True, text=True)
    now = datetime.now(timezone.utc)
    rows = analyse(latest_snapshots(), now)
    if "--json" in sys.argv:
        print(json.dumps(rows, indent=1)); return
    print("%-7s %-22s %5s %5s %-16s %6s %7s %6s %9s %s" % ("cli", "window", "used", "left", "resets", "hours",
          "onpace", "slack", "burn%/h", "short_ok"))
    for r in rows:
        print("%-7s %-22s %5s %5s %-16s %6s %7s %6s %9s %s" % (r["cli"], r["window"][:22], r["used_pct"], r["left_pct"],
              r["reset_local"], r["hours_to_reset"], r["on_pace_used"], r["slack"], r["burn_needed_pct_per_h"],
              "yes" if r["available_now"] else "NO (%s%%)" % r["short_window_used"]))


if __name__ == "__main__":
    main()
