# Notes for AI agents

- Using QuotaMaxxer: read `SKILL.md` and follow it. Run commands from the repository root.
- Answering "how much quota is left?": run `python3 scripts/headroom.py --fresh` and report, per CLI, % left, reset time and how far behind or ahead of an even pace it is.
- Delegating work: follow the routing rule in `SKILL.md` (quality gate, then availability, then most quota expiring soonest) and run it with `scripts/run.py` so it is logged.
- Never run two usage probes or runs on the same CLI at the same time.
- Never commit `lab/ledger/`, `lab/snapshots/`, `lab/runs/`, `lab/STATE.md` or `lab/LOCAL.md`: they hold the user's private usage history.
- Ask the user before batches of runs that spend real quota.

## Changing the code
- Python 3.9 standard library only; no dependencies.
- Keep `usage.py` output stable: `{ts, cli, ok, plan, windows: [{name, used_pct, resets}], error, raw_path}`. Other scripts and agents parse it.
- When a CLI changes its usage screen, update the parser in `scripts/usage.py` and note the CLI version that was observed.
- Test a change with `python3 scripts/usage.py <cli>` for the CLI you touched, then `python3 scripts/headroom.py`.
