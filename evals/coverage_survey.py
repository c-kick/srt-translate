#!/usr/bin/env python3
"""
Survey translated subtitles against their sources.

For every *.nl.srt under the given folders that has a source subtitle next to
it (same name with .en.srt, or another language code via --source-lang), run
the coverage check and print one row. Use it to find incomplete translations
already in the library, and to see what normal figures look like before
changing a threshold in check_coverage.py.

Usage:
    python3 evals/coverage_survey.py /path/to/videos [MORE_DIRS...]
        [--source-lang en] [--only-incomplete] [--json]
        [--nl-dir /path/to/dutch-subs]   # take the .nl.srt from here instead

Columns: verdict, covered % of dialogue cues, NL cues / source cues, NL text /
source text, number of gaps, number of thin 5-minute stretches, file.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from check_coverage import analyze_coverage  # noqa: E402
from srt_utils import parse_srt_file  # noqa: E402


def survey(folders, source_lang, nl_dir):
    rows = []
    for folder in folders:
        for source in sorted(Path(folder).rglob(f"*.{source_lang}.srt")):
            name = source.name[: -len(f".{source_lang}.srt")] + ".nl.srt"
            translated = (Path(nl_dir) / name) if nl_dir else source.with_name(name)
            if not translated.is_file():
                continue
            source_cues, _ = parse_srt_file(str(source))
            nl_cues, _ = parse_srt_file(str(translated))
            if not source_cues:
                continue
            report = analyze_coverage(source_cues, nl_cues)
            report["file"] = str(translated)
            rows.append(report)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folders", nargs="+")
    parser.add_argument("--source-lang", default="en")
    parser.add_argument("--nl-dir", help="folder holding the .nl.srt files (default: next to the source)")
    parser.add_argument("--only-incomplete", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    rows = survey(args.folders, args.source_lang, args.nl_dir)
    if args.only_incomplete:
        rows = [row for row in rows if not row["complete"]]
    if args.json:
        print(json.dumps(rows, indent=2))
        return
    print("verdict     covered  cues  text  gaps  thin  file")
    for row in rows:
        verdict = "ok" if row["complete"] else "INCOMPLETE"
        print(
            f"{verdict:<10}  {row['coverage_pct']:>6}%  {row['cue_ratio']:>4}  {row['text_ratio']:>4}  "
            f"{len(row['gaps']):>4}  {len(row['thin_stretches']):>4}  {Path(row['file']).name}"
        )
    print(f"\n{sum(1 for row in rows if not row['complete'])} incomplete of {len(rows)} checked")


if __name__ == "__main__":
    main()
