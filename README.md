# QuotaMaxxer

**Use your AI quota before it expires.** QuotaMaxxer is an agent skill that hands work to the AI coding CLIs you already pay for: Claude Code, Codex, Grok Build and Antigravity. It picks by measured quality first, then by whichever subscription has the most quota about to reset unused, and it logs every run so its choices improve over time.

Website: https://desktop-commander.github.io/quotamaxxer/

```text
$ python3 scripts/headroom.py --fresh
cli     window                used  left resets            hours  onpace  slack  burn%/h short_ok
claude  weekly                   8    92 Tue 22 Dec 07:00   84.1    49.9   41.9     1.09 yes
agy     Gemini Models/weekly  0.07  99.9 Fri 25 Dec 15:42  164.8     1.9    1.8     0.61 yes
codex   weekly                  18    82 Thu 24 Dec 23:57  149.4    11.1   -6.9     0.55 yes
grok    plan                   4.0  96.0 Wed 13 Jan 13:13  618.6    14.1   10.1     0.16 yes
```
*Real output from the author's Mac, 18 December 2026. Claude's weekly quota is 42 points behind an even pace, so it gets the next suitable task.*

## Why

Since December 2026, ChatGPT's reasoning models share one metered allowance with Codex; only the Instant model stays unlimited ([OpenAI help](https://help.openai.com/en/articles/20001625-understanding-chatgpt-and-codex-shared-usage-limits)). Claude, Gemini and Grok were already metered with 5-hour and weekly windows. If you pay for several of these, each has its own clock, and whatever you don't use by the reset is gone. QuotaMaxxer treats them as one budget and aims to spend all of it on real work by the end of each week.

It is not tokenmaxxing. The goal isn't to burn tokens; it's to stop paid-for quota from expiring while sending each task to a CLI that is good at it.

## What it does

| Step | Command | Result |
|---|---|---|
| Set up CLIs | `python3 scripts/setup.py web --tunnel tailscale` | A phone-friendly page to install, update and sign in each CLI |
| Read quota | `python3 scripts/usage.py all` | % used and reset time for every window of every CLI, as JSON |
| Find what will expire | `python3 scripts/headroom.py --fresh` | Ranking by quota left per hour until reset, with availability |
| Delegate a task | `python3 scripts/run.py codex <task_id>` | Headless, sandboxed run in a throwaway copy, logged to a ledger |
| Learn | `lab/ledger/runs.jsonl` | Time, quota spent, pass/fail and tokens per run, for routing decisions |

## Install

Requirements: macOS (Linux should work, untested), Python 3.9+, `tmux`, and any of the four CLIs. Missing or signed-out CLIs can be fixed with the setup page below. Windows: the setup page and Grok/Antigravity quota reading are tested. Codex now uses a structured app-server probe without tmux, verified on macOS but not yet Windows. Claude still needs tmux (e.g. WSL).

Clone it into the skills folder your agent reads:

```bash
# Claude Code
git clone https://github.com/desktop-commander/quotamaxxer ~/.claude/skills/quotamaxxer
# Codex
git clone https://github.com/desktop-commander/quotamaxxer ~/.codex/skills/quotamaxxer
# Desktop Commander
git clone https://github.com/desktop-commander/quotamaxxer ~/.desktop-commander/skills/quotamaxxer
```

Then ask your agent: "How much AI quota do I have left this week?" or "Give this bug to whichever CLI should do it." The agent reads [`SKILL.md`](SKILL.md) and runs the scripts.

Without an agent:

```bash
cd ~/.claude/skills/quotamaxxer   # or wherever you cloned it
python3 scripts/headroom.py --fresh
```

## Set up the CLIs, also from your phone

Installing four CLIs and signing in to four accounts is the tedious part, and it's worse on a server, a remote desktop or a Mac you're away from. `setup.py` does it from a small web page:

```bash
python3 scripts/setup.py doctor                    # what's installed, which version, who's signed in
python3 scripts/setup.py web --tunnel tailscale    # prints a URL; open it on your phone
```

Each CLI gets a card with **Install**, **Update**, **Sign in** and **Test usage**. Sign-in uses each vendor's own flow, so no passwords pass through QuotaMaxxer:

| CLI | Sign-in on the page |
|---|---|
| Codex | device code: copy the code, open the link, paste it (turn on *Device code authorization* in ChatGPT Settings > Security if it's refused) |
| Grok Build | device code |
| Claude Code | open the link, sign in, paste the code back into the page |
| Antigravity | open the link, sign in with Google, paste the code back into the page |

How it stays safe:
- **Tailscale** (`--tunnel tailscale`, recommended) serves the page only to your own Tailscale devices. `--tunnel cloudflare --email you@example.com` gives a public quick tunnel behind a Cloudflare email PIN; `--tunnel none` keeps it on localhost.
- The URL carries a random token, and the page can only run fixed actions. It can't run arbitrary commands.
- Installers show the exact vendor command (`curl … | bash`, or `irm … | iex` on Windows) and run only after you confirm.
- Codes you paste go straight to the waiting sign-in process and are never logged.
- The page shuts itself down, tunnel included, after `--minutes` (default 30) or when you press Stop.

Tested on macOS and Windows; Linux should work. A Codex that came with the Codex desktop app updates through the app, not the Update button.

## How it reads each CLI

| CLI | Source | Precision |
|---|---|---|
| Claude Code | `/usage` screen, read through a detached tmux session | whole % |
| Codex | app-server `account/rateLimits/read`, with tmux `/status` fallback | whole % |
| Grok Build | `grok usage --json` | 0.1 %; can lag after a run |
| Antigravity | `agy usage --json` | fractional; weekly window starts on first use |

Codex uses its local structured app-server API first. For Claude and the Codex terminal fallback, the probe opens the CLI in an empty folder (`~/.cache/quotamaxxer/probe`), sends the slash command, reads the screen and closes it. It sends no prompt to the model. Override any binary path with `QUOTAMAXXER_<CLI>_BIN` and the time zone with `QUOTAMAXXER_TZ`.

## How it picks a CLI

1. **Quality first.** Only CLIs that have done well on this task type stay in.
2. **Room right now.** A CLI whose 5-hour or session window is 80%+ used sits out.
3. **Expiring soonest.** Of the rest, the most quota left per hour until reset wins.
4. **Log and learn.** Every run is recorded; about 1 in 5 tasks also runs on a challenger for a paired comparison, and the default changes only after 3 paired wins.

## First results

The same one-line bug, each CLI in a fresh sandboxed copy, 18 December 2026:

| CLI (model) | Result | Time | Quota spent |
|---|---|---|---|
| Claude Code (Opus 5.5) | pass | 7.6 s | +2 session points |
| Codex | pass | 13.5 s | under 1 point |
| Grok Build (grok-4.7, Free plan) | pass | 16.0 s | +1.5% of month (meter read 4% hours later) |
| Antigravity (Gemini 4 Neon Medium) | pass | 29.3 s | +0.27% of 5-hour window |

One test proves the plumbing, not which CLI is best.

## Repository layout

```text
SKILL.md                 instructions agents follow
scripts/setup.py         install, update and sign in CLIs, from a terminal or a phone
scripts/usage.py         read quota from each CLI
scripts/headroom.py      rank by quota that will expire unused
scripts/run.py           delegate one task, headless and sandboxed, and log it
lab/tasks/               shared task definitions (prompt, fixture, check)
lab/fixtures/            starting files for tasks
lab/SCIENTIFIC-METHOD.md how runs are measured and compared
docs/                    website (GitHub Pages)
```
Your own `lab/ledger/`, `lab/snapshots/`, `lab/runs/`, `lab/STATE.md` and `lab/LOCAL.md` stay on your machine (`.gitignore`).

## Status

Alpha. Working: a setup page to install, update and sign in the CLIs (tested on macOS and Windows), quota reading for all four CLIs, headroom ranking, headless runs with logging. Not yet: a routing table built from real runs, charts, a blind quality judge, scheduling. Issues and pull requests are welcome, especially usage readers for other CLIs.

## Caveats

- Usage screens change between CLI versions; the screen readers may need updating.
- Usage percentages are shared with everything else on the account, so small runs are noisy.
- Grok Build and Antigravity can run third-party models; QuotaMaxxer pins their own.
- On Windows the setup page runs sign-ins without a terminal; a CLI that insists on one may not show its paste-code prompt. Cancel and sign in at the machine if a sign-in stalls.

Made by [Eduards Ruzga](https://www.linkedin.com/in/eduardruzga/), co-founder of [Desktop Commander](https://desktopcommander.app). MIT licensed.
