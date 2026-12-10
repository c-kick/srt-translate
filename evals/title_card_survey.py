#!/usr/bin/env python3
"""Try on-screen-text detection on existing films, without translating anything.

For every English subtitle given (its filename must hold an IMDb ID), fetch a
foreign subtitle from OpenSubtitles, run detect_title_cards.py against the
English file and print how many cues were found, with samples.

    python3 evals/title_card_survey.py OUT_DIR FILM.en.srt [FILM.en.srt ...]

Each film costs one OpenSubtitles download from the daily quota. Files already
fetched into OUT_DIR are reused.
"""

import re
import subprocess
import sys
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from srt_utils import ms_to_timecode, parse_srt_file  # noqa: E402

RUN = str(SCRIPTS / "run-venv.sh")


def main():
    out_dir = Path(sys.argv[1])
    out_dir.mkdir(parents=True, exist_ok=True)
    for source in map(Path, sys.argv[2:]):
        title = source.name.split(" {")[0].split(" [")[0]
        match = re.search(r"tt(\d+)", source.name)
        if not match:
            print(f"\n## {title}\nno IMDb ID in filename")
            continue
        imdb = match.group(1)
        foreign = out_dir / f"tt{imdb}.foreign.srt"
        cards = out_dir / f"tt{imdb}.cards.srt"
        note = "reused"
        if not foreign.exists() or foreign.stat().st_size == 0:
            fetch = subprocess.run(
                [RUN, str(SCRIPTS / "fetch_foreign_subtitle.py"), imdb, "--output", str(foreign)],
                capture_output=True, text=True,
            )
            lines = (fetch.stdout + fetch.stderr).strip().splitlines()
            note = next((line for line in lines if line.startswith(("Found", "NOT FOUND", "SKIP"))), lines[-1] if lines else "")
            time.sleep(2)  # stay under the API's rate limit
        print(f"\n## {title} (tt{imdb})\nforeign subtitle: {note}")
        if not foreign.exists() or foreign.stat().st_size == 0:
            continue
        cards.unlink(missing_ok=True)
        detect = subprocess.run(
            [RUN, str(SCRIPTS / "detect_title_cards.py"), str(source), str(foreign), "--output", str(cards)],
            capture_output=True, text=True,
        )
        print((detect.stdout + detect.stderr).strip())
        if not cards.exists() or cards.stat().st_size == 0:
            continue
        found, _ = parse_srt_file(str(cards))
        english, _ = parse_srt_file(str(source))
        print(f"detected: {len(found)} (English subtitle has {len(english)} cues)")
        for cue in found[:12]:
            print(f"  {ms_to_timecode(cue.start_ms)[:8]}  {' / '.join(cue.text.splitlines())[:90]}")
        if len(found) > 12:
            print(f"  … and {len(found) - 12} more")


if __name__ == "__main__":
    main()
