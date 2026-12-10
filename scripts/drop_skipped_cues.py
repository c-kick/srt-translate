#!/usr/bin/env python3
"""
Remove cues whose text is exactly [SKIP] from an SRT, in place.

In --augment-missing mode the translator marks on-screen text that must not be
subtitled (the film's title, credits, lyrics) with [SKIP] instead of leaving
the cue out, so the cue count can still be checked. This drops those cues
before the rest is merged into the Dutch subtitle.

Usage:
    python3 drop_skipped_cues.py FILE.srt

Prints the number of cues removed.
"""

from __future__ import annotations

import re
import sys

from srt_utils import Subtitle, parse_srt_file, write_srt

_TAGS = re.compile(r'<[^>]+>')


def is_skipped(text: str) -> bool:
    return _TAGS.sub('', text).strip().upper() == '[SKIP]'


def drop_skipped(path: str) -> int:
    cues, errors = parse_srt_file(path)
    if errors:
        raise ValueError(f"SRT parse errors: {'; '.join(errors[:3])}")
    kept = [cue for cue in cues if not is_skipped(cue.text)]
    removed = len(cues) - len(kept)
    if removed:
        write_srt(
            [Subtitle(index=i, start_ms=c.start_ms, end_ms=c.end_ms, text=c.text) for i, c in enumerate(kept, start=1)],
            path,
        )
    return removed


if __name__ == "__main__":
    print(drop_skipped(sys.argv[1]))
