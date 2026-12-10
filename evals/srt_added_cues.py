#!/usr/bin/env python3
"""List the cues that NEW.srt has and OLD.srt does not (compared by start time).

    python3 evals/srt_added_cues.py OLD.srt NEW.srt
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from srt_utils import ms_to_timecode, parse_srt_file  # noqa: E402

old, _ = parse_srt_file(sys.argv[1])
new, _ = parse_srt_file(sys.argv[2])
old_starts = {cue.start_ms for cue in old}
added = [cue for cue in new if cue.start_ms not in old_starts]
print(f"{len(old)} -> {len(new)} cues, {len(added)} added")
for cue in added:
    print(f"{ms_to_timecode(cue.start_ms)[:8]}  {' / '.join(cue.text.splitlines())}")
