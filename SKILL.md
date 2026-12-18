---
name: quotamaxxer
description: QuotaMaxxer - use every AI subscription's quota before it resets. Checks usage and reset times for the Claude Code, Codex, Grok Build and Antigravity CLIs, delegates tasks to whichever is good enough and has the most quota about to expire, runs them headless, and logs speed, quota spent and quality so routing improves over time. Use when asked how much AI quota or usage is left, what resets when, to hand a task to another CLI or agent, or to compare CLIs or models.
---

# QuotaMaxxer

Spend the quota you already pay for before it resets, on work that matters, and measure the result.

Run every command from this skill's folder. Layout:
- `scripts/` - the tools: `usage.py` (read quota), `headroom.py` (what will expire unused), `run.py` (delegate one task and log it).
- `lab/` - this machine's evidence: `ledger/`, `snapshots/`, `runs/`, `experiments/`, `STATE.md`. Private; never commit it (only `lab/tasks/`, `lab/fixtures/` and the method files are shared).
- If `lab/LOCAL.md` exists, read it first: it holds this machine's accounts, plans and quirks.

## Supported CLIs
| CLI | Binary | How usage is read | Pin this model |
|---|---|---|---|
| Claude Code | `claude` | `/usage` screen, read through tmux | your choice (default model) |
| Codex | `codex` | `/status` screen, read through tmux | your choice (default model) |
| Grok Build | `grok` | `grok usage --json` | an xAI model, e.g. `grok-4.7` |
| Antigravity | `agy` | `agy usage --json` | a Gemini model, e.g. `Gemini 4 Neon (Medium)` |

Binaries are found on PATH, then in `~/.local/bin`, `/opt/homebrew/bin`, `/usr/local/bin`; override with `QUOTAMAXXER_<CLI>_BIN`. Grok Build and Antigravity can also run Claude and GPT models: always pin their own model, or you are measuring someone else's model through their harness.

## 1. Check quota
```bash
python3 scripts/usage.py all          # JSON per CLI: plan, windows [{name, used_pct, resets}]
python3 scripts/usage.py codex        # one CLI: claude | codex | grok | agy
python3 scripts/usage.py all --log    # also append to lab/snapshots/usage.jsonl (history)
```
Takes about 40 s for all four. Claude and Codex report whole percentage points only. A usage number can lag after a run (seen with Grok). Never run two probes or runs on the same CLI at once.

## 2. See what will expire unused
```bash
python3 scripts/headroom.py --fresh   # probe, log, then rank; omit --fresh to use the last snapshot
python3 scripts/headroom.py --json
```
For each weekly or monthly window: used, left, reset time, hours to reset, on-pace used (if spent evenly), slack (on-pace minus used; positive means underused), burn needed (% per hour to use it all before reset), and whether the 5-hour/session window is under 80%. Some windows only start on first use (Antigravity), so their unused quota is not yet expiring.

## 3. Choose a CLI for a task
1. Quality gate: keep CLIs whose measured (or, with fewer than 3 runs, researched) quality for this task type is close to the best. Quota never beats quality.
2. Availability: drop CLIs whose 5-hour or session window is 80% or more used.
3. Expiring capacity: of the rest, pick the highest burn needed; tie-break on slack.
4. Log the choice with the run, so capacity-based routing can itself be evaluated.

## 4. Delegate and log
```bash
python3 scripts/run.py <claude|codex|grok|agy> <task_id> [--model M] [--rep N] [--note TEXT]
```
A task is `lab/tasks/<task_id>/task.json`: `prompt`, `fixture` (folder under `lab/fixtures/` or null), `check` (shell command run in the work folder; exit 0 = pass; `{TASK_DIR}` expands to the task folder), `timeout_s`. Each run gets a fresh git copy of the fixture under `lab/runs/<run_id>/work`, never a real repo, with the CLI sandboxed. One row goes to `lab/ledger/runs.jsonl`: wall time, exit code, check pass, tokens, usage before, after and delta, final text, changes.patch.
Ask the user before batches that spend real quota.

## 5. Improve by experiment (always on)
1. Every delegation is an observation. No unlogged delegations.
2. Routing is a set of hypotheses: each task type has an incumbent CLI/model and a challenger, with evidence (runs, pass rate, median quota spent, median time, confidence, date).
3. About one task in five also runs on the challenger with the same prompt and starting files: a paired comparison.
4. Switch rule, decided in advance: the challenger replaces the incumbent after at least 3 paired runs with an equal or better pass rate and better quality per quota point. Losses are recorded too.
5. The skill tracks four numbers monthly: first-try success, quality per quota point, median time, and regret (how often the CLI not chosen did better). It counts as improving only if they improve.
6. A monthly research run (`lab/tasks/research-model-landscape`) brings in new models and plan changes as challengers, never as the default.
7. Write down decisions in `lab/STATE.md` (append only) and one `lab/experiments/E###.md` per experiment. Method: `lab/SCIENTIFIC-METHOD.md`.

## Not built yet
Routing table from real runs, usage-over-time charts, a blind quality judge for open-ended tasks, a recurring schedule.
