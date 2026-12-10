#!/usr/bin/env python3
"""
Summarise a bench_codex_models.sh run as a markdown table.

Usage:
    python3 evals/bench_summary.py SOURCE_SRT OUT_DIR [--json]

Per model: whether the translation ended complete, how many agent invocations
that took and how many of them stopped early, wall time, tokens, and
validate_srt.py figures for the draft.
"""

import json
import re
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def tokens_used(logs):
    total = 0
    for run_log in logs.glob("codex_run_*.log"):
        lines = run_log.read_text(encoding="utf-8", errors="replace").splitlines()
        for position, line in enumerate(lines[:-1]):
            if line.strip() == "tokens used":
                total += int(lines[position + 1].replace(",", "").strip() or 0)
    return total


def summarise(run_dir, source):
    result = json.loads((run_dir / "result.json").read_text())
    log = (run_dir / "run.log").read_text(encoding="utf-8", errors="replace")
    reports = re.findall(r"^\[\d\d:\d\d:\d\d\] COVERAGE (\{.*\})$", log, re.MULTILINE)
    coverage = json.loads(reports[-1]) if reports else {}
    drafts = list((run_dir / "logs").glob("work_*/draft.nl.srt"))
    validation = {}
    if drafts:
        output = subprocess.run(
            [sys.executable, str(SCRIPTS / "validate_srt.py"), str(drafts[0]), "--summary"],
            capture_output=True, text=True,
        ).stdout
        try:
            validation = json.loads(output)
        except ValueError:
            validation = {}
    stats = validation.get("stats", {})
    return {
        "model": result["model"],
        "effort": result["effort"],
        "exit": result["exit"],
        "complete": coverage.get("complete"),
        "coverage_pct": coverage.get("coverage_pct"),
        "invocations": len(re.findall(r"── Translation invocation \d+", log)),
        "stopped_early": len(re.findall(r"WARNING: Agent stopped early", log)),
        "seconds": result["seconds"],
        "tokens": tokens_used(run_dir / "logs"),
        "draft_cues": validation.get("total_cues"),
        "errors": validation.get("error_count"),
        "warnings": validation.get("warning_count"),
        "cps_avg": round(stats["cps_avg"], 1) if "cps_avg" in stats else None,
        "cps_above_hard": stats.get("cps_above_hard"),
        "draft": str(drafts[0]) if drafts else None,
    }


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(1)
    source, out_dir = sys.argv[1], Path(sys.argv[2])
    rows = [summarise(path.parent, source) for path in sorted(out_dir.glob("*/result.json"))]
    if "--json" in sys.argv:
        print(json.dumps(rows, indent=2))
        return
    columns = ["model", "effort", "complete", "coverage_pct", "invocations", "stopped_early",
               "seconds", "tokens", "draft_cues", "errors", "warnings", "cps_avg", "cps_above_hard"]
    print("| " + " | ".join(columns) + " |")
    print("|" + "---|" * len(columns))
    for row in rows:
        print("| " + " | ".join(str(row[column]) for column in columns) + " |")


if __name__ == "__main__":
    main()
