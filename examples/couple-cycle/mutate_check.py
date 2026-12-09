#!/usr/bin/env python3
"""Step-omission mutation check: does each assertion actually depend on what it claims to verify?

A suite that is green on the first run proves little — the first draft of these scenarios
contained assertions that passed whatever the app did (e.g. "month changed" asserted on a
header card that never changes). For every assert step this script:

  1. finds the nearest preceding state-changing step (the assertion's presumed *cause*),
  2. replays the scenario up to the assertion WITHOUT that step,
  3. expects the assertion to FAIL. If it still passes, repeats with the next-earlier causes
     (up to DEEP, never crossing a reset/navigation). An assertion that survives *every* single
     removal is a SURVIVOR: it is vacuous, or depends on something this check cannot remove.

Causes that are navigations/reloads are skipped (a persistence check legitimately survives
"no reload" — the state is simply still there).

Usage:  python mutate_check.py [SCENARIO_DIR] [name | name#step ...]   (default: all cc_*.json)
        name#step re-checks only that assertion (1-based step number) — handy for survivors.
Each mutant replays a prefix in a real browser (~seconds); the whole suite takes minutes.
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from blackbox_mcp.testing import runner

CAUSES = {"interact", "upload", "expect_download", "set_viewport"}
DEEP = 6          # how many earlier cause steps to try before calling an assertion a survivor


def candidates(steps: list[dict], i: int) -> list[int] | None:
    """Indices of cause steps for assertion i, nearest first; None if its cause is a navigation."""
    out: list[int] = []
    for k in range(i - 1, -1, -1):
        act = steps[k].get("action")
        if act in ("navigate", "reset_session"):
            return out or None
        if act in CAUSES:
            out.append(k)
            if len(out) > DEEP:
                break
    return out or None


async def check(path: Path, only: set[int] | None = None) -> list[dict]:
    steps = json.loads(path.read_text(encoding="utf-8"))["steps"]
    out: list[dict] = []
    for i, step in enumerate(steps):
        if step.get("action") not in ("assert", "assert_") or (only and i + 1 not in only):
            continue
        row = {"scenario": path.stem, "step": i + 1, "tag": step.get("tag"),
               "assert": f"{step['kind']} {step['target']!r} {step.get('expected', '')!r}".strip(),
               "removed": None, "verdict": "skipped"}
        cands = candidates(steps, i)
        for j in cands or []:
            res = await runner.run(steps[:j] + steps[j + 1:i + 1], name="mutant", continue_on_fail=True)
            if not res["steps"][-1]["passed"]:
                row["verdict"] = "killed"
                row["removed"] = f"#{j + 1} {steps[j].get('type') or steps[j]['action']} {steps[j].get('selector', '')!r}"
                break
            row["verdict"] = "survived"
        out.append(row)
        extra = f"  (by {row['removed']})" if row["verdict"] == "killed" and row["removed"] else ""
        print(f"  {row['verdict']:8} {path.stem}#{row['step']} [{row['tag']}] {row['assert']}{extra}", flush=True)
    return out


async def main() -> None:
    args = sys.argv[1:]
    d = Path(args[0]) if args and Path(args[0]).is_dir() else Path.home() / "ui-blackbox" / "scenarios"
    wanted: dict[str, set[int]] = {}
    for a in args:
        if Path(a).is_dir():
            continue
        name, _, step = a.partition("#")
        wanted.setdefault(name, set())
        if step:
            wanted[name].add(int(step))
    files = [d / f"{n}.json" for n in wanted] or sorted(d.glob("cc_*.json"))
    rows: list[dict] = []
    for f in files:
        print(f"== {f.stem}", flush=True)
        rows += await check(f, wanted.get(f.stem) or None)
    survivors = [r for r in rows if r["verdict"] == "survived"]
    print(f"\nassertions: {len(rows)} · killed {sum(r['verdict'] == 'killed' for r in rows)} · "
          f"survived {len(survivors)} · skipped {sum(r['verdict'] == 'skipped' for r in rows)}")
    for r in survivors:
        print(f"  SURVIVOR {r['scenario']}#{r['step']} [{r['tag']}] {r['assert']}")


if __name__ == "__main__":
    asyncio.run(main())
