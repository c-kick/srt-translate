#!/usr/bin/env python3
"""
Identify likely burned-in title-card cues by comparing local subtitle files.

Privacy boundary: this script is local-only. It reads a synced English SRT and
a previously downloaded foreign SRT, compares cue timings, and writes matching
title-card candidates. It does not perform network requests.

Usage:
    python3 detect_title_cards.py EN_SRT FOREIGN_SRT --output title_cards.srt

Exit codes:
    0  Title cards found and written
    1  No title cards found
    2  Input or parse error
"""

from __future__ import annotations

import argparse
import bisect
import re
import statistics
import sys
from pathlib import Path

from srt_utils import Subtitle, parse_srt_file, write_srt

# A foreign cue is a title card candidate if no EN cue starts within this window.
TITLE_CARD_GAP_MS = 1500
# Ignore very short cues, which are usually parser noise or music fragments.
MIN_DURATION_MS = 400
# Estimate a global offset by clustering plausible EN/foreign start deltas.
ALIGNMENT_BIN_MS = 500
MAX_GLOBAL_OFFSET_MS = 120000
MIN_PRIMARY_CLUSTER_SIZE = 2
# A foreign subtitle made for a 25 fps or 24 fps copy runs at another speed
# than one made for 23.976 fps: try these stretch factors when aligning.
SPEED_RATIOS = (1.0, 25 / 23.976, 23.976 / 25, 24 / 23.976, 23.976 / 24, 25 / 24, 24 / 25)
# A foreign cue "lines up" when an English cue starts within this distance.
LINE_UP_MS = 1000
# Below this share of foreign cues lining up, the foreign subtitle belongs to
# another cut of the film: every stretch that differs would look like
# on-screen text. Measured 2026-12-10 on eight films: pairs that gave real
# on-screen text lined up for 90-100%, pairs that gave mostly stray dialogue
# for 50-68%.
MIN_LINE_UP_RATE = 0.75
# The rate only means something with enough cues to compare.
MIN_CUES_FOR_RATE = 30

# The foreign file is downloaded from the internet and its text reaches the
# translating agent. On-screen text is short: anything long, and any absurd
# number of cues, is not passed on.
MAX_CARD_CHARS = 200
MAX_CARDS = 400

_TAGS = re.compile(r'<[^>]+>|\{\\[^}]*\}')
_LYRICS = re.compile(r'[♪♫♬]|^\s*#|#\s*$')
_BRACKETED = re.compile(r'\[[^\]]*\]|\([^)]*\)')
_LETTERS = re.compile(r'[^\W\d_]')
# Credits and advertising that subtitle makers add to their own file.
_CREDITS = re.compile(
    r'www\.|https?:|\.(?:com|org|net|info|tv|ro|pl|es|br)\b|opensubtitles|subtit|subt[íi]tul|sous-titr|untertitel'
    r'|sottotitol|napisy|t[łl]umaczenie|traduc|traducci|tradu[çc][ãa]o|synchro|sincron|\bsinc\b|\bsync\b'
    r'|adapta(?:re|ci[óo]n|[çc][ãa]o)|\bpresenta\b|ripped by|encoded by',
    re.IGNORECASE,
)


def noise_reason(text: str) -> str | None:
    """Why a foreign cue cannot be on-screen text, or None when it can."""
    plain = _TAGS.sub('', text)
    if _LYRICS.search(plain):
        return 'lyrics'
    if not _LETTERS.search(_BRACKETED.sub('', plain)):
        return 'sound description'
    if _CREDITS.search(plain):
        return 'subtitle credits'
    return None


def line_up_rate(english_starts: list[int], foreign_starts: list[int]) -> float:
    """Share of foreign cues that have an English cue starting close by."""
    if not foreign_starts:
        return 0.0
    hits = 0
    for start in foreign_starts:
        idx = bisect.bisect_left(english_starts, start)
        nearby = english_starts[max(0, idx - 1): idx + 1]
        if nearby and min(abs(n - start) for n in nearby) <= LINE_UP_MS:
            hits += 1
    return hits / len(foreign_starts)


def best_alignment(english_cues: list[Subtitle], foreign_cues: list[Subtitle]) -> tuple[float, int, float] | None:
    """(speed ratio, offset in ms, line-up rate) that fits the foreign file best."""
    english_starts = sorted(cue.start_ms for cue in english_cues)
    best = None
    # A handful of cues cannot tell a speed difference from coincidence.
    ratios = SPEED_RATIOS if len(foreign_cues) >= MIN_CUES_FOR_RATE else (1.0,)
    for ratio in ratios:
        stretched = [
            Subtitle(index=c.index, start_ms=round(c.start_ms * ratio), end_ms=round(c.end_ms * ratio), text=c.text)
            for c in foreign_cues
        ]
        offset = estimate_timeline_offset(english_cues, stretched)
        if offset is None:
            continue
        starts = [c.start_ms + offset for c in stretched if c.duration_ms >= MIN_DURATION_MS and c.text.strip()]
        rate = line_up_rate(english_starts, starts)
        # Prefer the unstretched file unless stretching clearly fits better.
        if best is None or rate > best[2] + 0.05:
            best = (ratio, offset, rate)
    return best


def strongest_delta_cluster(deltas: list[int], alignment_bin_ms: int) -> list[int]:
    clusters: dict[int, list[int]] = {}
    for delta in deltas:
        bucket = round(delta / alignment_bin_ms)
        clusters.setdefault(bucket, []).append(delta)

    return max(
        clusters.values(),
        key=lambda values: (len(values), -abs(statistics.median(values))),
    )


def estimate_timeline_offset(
    english_cues: list[Subtitle],
    foreign_cues: list[Subtitle],
    alignment_bin_ms: int = ALIGNMENT_BIN_MS,
    max_offset_ms: int = MAX_GLOBAL_OFFSET_MS,
) -> int | None:
    """Return the ms offset to add to foreign cues to align them to English."""
    en_starts = sorted(cue.start_ms for cue in english_cues)
    nearest_deltas: list[int] = []

    for cue in foreign_cues:
        if cue.duration_ms < MIN_DURATION_MS or not cue.text.strip():
            continue
        idx = bisect.bisect_left(en_starts, cue.start_ms)
        nearby = en_starts[max(0, idx - 1): idx + 2]
        if nearby:
            nearest = min(nearby, key=lambda start: abs(start - cue.start_ms))
            delta = nearest - cue.start_ms
            if abs(delta) <= max_offset_ms:
                nearest_deltas.append(delta)

    if nearest_deltas:
        best_cluster = strongest_delta_cluster(nearest_deltas, alignment_bin_ms)
        if len(best_cluster) >= MIN_PRIMARY_CLUSTER_SIZE:
            offset = round(statistics.median(best_cluster))
            if abs(offset) > max_offset_ms:
                return None
            return offset

    all_pair_deltas: list[int] = []
    for cue in foreign_cues:
        if cue.duration_ms < MIN_DURATION_MS or not cue.text.strip():
            continue
        min_start = cue.start_ms - max_offset_ms
        max_start = cue.start_ms + max_offset_ms
        left = bisect.bisect_left(en_starts, min_start)
        right = bisect.bisect_right(en_starts, max_start)
        for start in en_starts[left:right]:
            all_pair_deltas.append(start - cue.start_ms)

    if not all_pair_deltas:
        return None

    best_cluster = strongest_delta_cluster(all_pair_deltas, alignment_bin_ms)
    offset = round(statistics.median(best_cluster))
    if abs(offset) > max_offset_ms:
        return None
    return offset


def shift_cue(cue: Subtitle, offset_ms: int) -> Subtitle:
    start_ms = max(0, cue.start_ms + offset_ms)
    end_ms = max(start_ms + 1, cue.end_ms + offset_ms)
    return Subtitle(index=cue.index, start_ms=start_ms, end_ms=end_ms, text=cue.text)


def has_matching_english_cue(
    english_cues: list[Subtitle],
    cue: Subtitle,
    padding_ms: int,
) -> bool:
    for english in english_cues:
        if english.end_ms < cue.start_ms - padding_ms:
            continue
        if english.start_ms > cue.end_ms + padding_ms:
            return False
        return True
    return False


def find_title_cards(
    english_cues: list[Subtitle],
    foreign_cues: list[Subtitle],
    gap_ms: int = TITLE_CARD_GAP_MS,
    min_duration_ms: int = MIN_DURATION_MS,
    stats: dict | None = None,
) -> list[Subtitle]:
    stats = stats if stats is not None else {}
    alignment = best_alignment(english_cues, foreign_cues)
    if alignment is None:
        stats["rejected"] = "the foreign subtitle could not be aligned with the English one"
        return []
    ratio, offset_ms, rate = alignment
    stats.update(speed_ratio=round(ratio, 5), offset_ms=offset_ms, line_up_rate=round(rate, 3))
    if len(foreign_cues) >= MIN_CUES_FOR_RATE and rate < MIN_LINE_UP_RATE:
        stats["rejected"] = (
            f"only {round(rate * 100)}% of the foreign cues line up with the English subtitle; "
            "it was made for another cut of the film"
        )
        return []

    english_by_start = sorted(english_cues, key=lambda cue: cue.start_ms)
    candidates: list[Subtitle] = []
    dropped: dict[str, int] = {}

    for cue in foreign_cues:
        if cue.duration_ms < min_duration_ms:
            continue
        if not cue.text.strip():
            continue

        stretched = Subtitle(
            index=cue.index, start_ms=round(cue.start_ms * ratio), end_ms=round(cue.end_ms * ratio), text=cue.text
        )
        shifted = shift_cue(stretched, offset_ms)
        if has_matching_english_cue(english_by_start, shifted, gap_ms):
            continue
        reason = noise_reason(cue.text)
        if not reason and len(cue.text) > MAX_CARD_CHARS:
            reason = 'too long'
        if reason:
            dropped[reason] = dropped.get(reason, 0) + 1
            continue
        candidates.append(shifted)

    stats["dropped"] = dropped
    if len(candidates) > MAX_CARDS:
        stats["rejected"] = f"{len(candidates)} candidate cues is more than any film has on-screen text"
        return []
    return candidates


def detect_title_cards(
    english_srt: str | Path,
    foreign_srt: str | Path,
    output_path: str | Path,
    gap_ms: int = TITLE_CARD_GAP_MS,
    min_duration_ms: int = MIN_DURATION_MS,
    stats: dict | None = None,
) -> int:
    english_cues, english_errors = parse_srt_file(str(english_srt))
    foreign_cues, foreign_errors = parse_srt_file(str(foreign_srt))
    if english_errors:
        raise ValueError(f"English SRT parse errors: {'; '.join(english_errors[:3])}")
    if foreign_errors:
        raise ValueError(f"Foreign SRT parse errors: {'; '.join(foreign_errors[:3])}")

    stats = stats if stats is not None else {}
    candidates = find_title_cards(english_cues, foreign_cues, gap_ms, min_duration_ms, stats)
    if not candidates:
        return 0

    output_cues = [
        Subtitle(index=i, start_ms=cue.start_ms, end_ms=cue.end_ms, text=cue.text)
        for i, cue in enumerate(candidates, start=1)
    ]
    write_srt(output_cues, str(output_path))
    return len(output_cues)


def main() -> int:
    parser = argparse.ArgumentParser(description="Detect title-card cues from local subtitle files")
    parser.add_argument("english_srt", metavar="EN_SRT", help="Path to the synced English SRT")
    parser.add_argument("foreign_srt", metavar="FOREIGN_SRT", help="Path to the downloaded foreign SRT")
    parser.add_argument("--output", default="title_cards.srt", help="Output SRT path")
    parser.add_argument("--gap-ms", type=int, default=TITLE_CARD_GAP_MS, help="Nearby English cue window in ms")
    parser.add_argument("--min-duration-ms", type=int, default=MIN_DURATION_MS, help="Minimum cue duration in ms")
    args = parser.parse_args()

    stats: dict = {}
    try:
        count = detect_title_cards(
            args.english_srt,
            args.foreign_srt,
            args.output,
            args.gap_ms,
            args.min_duration_ms,
            stats,
        )
    except Exception as e:
        print(f"SKIP: Failed to detect title cards: {e}", file=sys.stderr)
        return 2

    dropped = ", ".join(f"{n} {reason}" for reason, n in (stats.get("dropped") or {}).items())
    fit = ""
    if "line_up_rate" in stats:
        fit = f" Alignment: offset {stats['offset_ms']} ms, speed x{stats['speed_ratio']}, {round(stats['line_up_rate'] * 100)}% of foreign cues line up."
    if dropped:
        fit += f" Left out: {dropped}."
    if stats.get("rejected"):
        print(f"REJECTED: {stats['rejected']}.{fit}")
        return 1
    if count == 0:
        print(f"No title cards detected (all foreign cues have matching EN cues nearby).{fit}")
        return 1

    print(f"Found {count} title card cue(s) -> {args.output}.{fit}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
