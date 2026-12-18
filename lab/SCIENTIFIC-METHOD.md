# How QuotaMaxxer measures and compares CLIs

## Question
For each kind of task, which CLI (and model) gives acceptable quality for the least quota and time?

## Metrics (one row per run in lab/ledger/runs.jsonl)
- Speed: wall_s, from start to exit.
- Quota spent: usage_delta, the change in % used for each window. Each CLI has its own units, so compare across CLIs as "share of that plan", not dollars. Tokens and cost are recorded when the CLI reports them; vendors count tokens differently (some include cached input), so normalize before comparing.
- Quality: check_pass (task-defined, objective) first; a blind side-by-side judgement second.
- Reliability: exit_code, timed_out, is_error.

## Controls
- Same prompt, same starting files (fresh git copy), same timeout.
- CLIs called by absolute path; model pinned and recorded.
- Sandboxed to the work folder: Claude acceptEdits with sandbox settings and --strict-mcp-config; Codex --sandbox workspace-write; Grok --sandbox enabled and --no-memory; Antigravity --sandbox.
- Known confounds, recorded rather than hidden: user-level config differs per CLI (instructions files, skills, MCP servers); cold versus warm caches change quota use a lot; usage meters are coarse and shared with everything else on the account.

## Noise rules
- Run one CLI at a time so its usage change can be attributed.
- A change of 0-1 points is below resolution; estimate per-run cost from batches: (used after N runs - used before) / N.
- Ignore changes that cross a window reset (usage going down).
- Re-read usage a while after a run as well: some meters lag.
- Note any other use of the account during a batch.

## Evidence needed for a claim
- At least 3 runs per CLI per task type, in a consistent direction; otherwise "inconclusive".
- A challenger replaces the default only after at least 3 paired runs with an equal or better pass rate and better quality per quota point.

## Budget
- Ask the owner before batches that spend real quota.
- Stop using a CLI for the rest of a batch once any of its windows passes 80% used.
