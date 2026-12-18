#!/usr/bin/env python3
"""Structural check for research-model-landscape (run in the work dir).
Passes when the three files exist, parse, and every claim cites existing sources.
Prints metrics used for comparison. Does NOT judge truth: that is the fact-check step."""
import json, sys
from collections import Counter
from pathlib import Path

problems, m = [], {}
for f in ("findings.md", "claims.json", "sources.json"):
    if not Path(f).exists():
        problems.append("missing " + f)
if problems:
    print("FAIL", problems); sys.exit(1)
try:
    claims = json.loads(Path("claims.json").read_text())
    sources = json.loads(Path("sources.json").read_text())
except ValueError as e:
    print("FAIL bad json:", e); sys.exit(1)
ids = {s.get("id") for s in sources}
dangling = [c for c in claims if not c.get("source_ids") or not set(c["source_ids"]) <= ids]
dated = [s for s in sources if s.get("published")]
recent = [s for s in dated if str(s["published"]) >= "2026-09-19"]
m = {"claims": len(claims), "sources": len(sources), "dangling_claims": len(dangling),
     "source_types": dict(Counter(s.get("type") for s in sources)),
     "domains": len({(s.get("url") or "").split("/")[2] for s in sources if "//" in (s.get("url") or "")}),
     "dated_sources": len(dated), "sources_last_90d": len(recent),
     "clis_covered": sorted({c.get("cli") for c in claims}),
     "task_types_covered": len({c.get("task_type") for c in claims}),
     "findings_words": len(Path("findings.md").read_text().split())}
Path("metrics.json").write_text(json.dumps(m, indent=1))
print(json.dumps(m, indent=1))
ok = m["claims"] >= 10 and m["sources"] >= 5 and not dangling
print("PASS" if ok else "FAIL structural minimums (>=10 claims, >=5 sources, no dangling cites)")
sys.exit(0 if ok else 1)
