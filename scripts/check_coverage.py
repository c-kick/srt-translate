#!/usr/bin/env python3
"""
Check whether a translated SRT covers its source SRT.

A translation agent can stop early and report "incomplete" while still exiting
cleanly. Cue counts cannot reveal that (SDH removal and merging legitimately
lower the count), so this compares by time: a source cue is covered when a
translated cue overlaps it. Runs of consecutive uncovered dialogue cues are
reported as gaps.

Usage:
    python check_coverage.py source.en.srt draft.nl.srt
    python check_coverage.py source.en.srt draft.nl.srt --start 1 --end 1200
    python check_coverage.py source.en.srt draft.nl.srt --field first_missing
    python check_coverage.py source.en.srt draft.nl.srt --sort   # also fix cue order

Output (JSON):
    {
        "complete": false,
        "source_cues": 2201,        # cues in the checked range
        "required_cues": 2201,      # minus SDH-only cues (unless --keep-sdh)
        "covered_cues": 149,
        "coverage_pct": 6.8,
        "translation_cues": 82,     # cue count of the translation
        "cue_ratio": 0.04,          # translation cues / required source cues
        "text_ratio": 0.07,         # translated letters / source letters
        "thin_stretches": [...],    # 5-minute windows with under 30% of the source text
        "reasons": ["gaps", "low_coverage", "thin_stretches", "low_text_volume", "low_cue_count"],
        "first_missing": 82,        # first cue of the first gap, or null
        "gaps": [{"start": 82, "end": 1200, "count": 1119,
                  "start_time": "00:04:40,000", "end_time": "00:55:36,000"}]
    }

Exit code: 0 complete, 1 incomplete, 2 usage or parse error.
"""

import argparse
import bisect
import json
import re
import sys
from pathlib import Path

from srt_utils import ms_to_timecode, parse_srt_file

# A run of this many consecutive untranslated dialogue cues is a gap. Shorter
# runs are normal: translators drop standalone acknowledgements and fillers.
DEFAULT_GAP_MIN = 8
# Below this share of covered dialogue cues the translation is incomplete even
# without one long gap.
DEFAULT_MIN_PCT = 85.0
# Post-processing retimes cues (trim to speech, extend for reading speed), so
# allow some slack when matching final output against the source.
DEFAULT_TOLERANCE_MS = 500

_SDH_BRACKETS = re.compile(r'\[[^\]]*\]|\([^)]*\)')
_SDH_MUSIC = re.compile(r'[♪♫]')
_SDH_LEFTOVER = re.compile(r'[\s\-–—.,!?:;"\'#*]+')
_TAGS = re.compile(r'<[^>]+>|\{\\[^}]*\}')
_MARKERS = re.compile(r'\[SC\]|\[NM\]')

# Text volume: a window of the film whose translation holds less than this
# share of the source text is "thin". Catches a translation that spans the
# time (merged cues) but dropped most of what was said.
DEFAULT_WINDOW_MS = 5 * 60 * 1000
DEFAULT_THIN_RATIO = 0.30
# Whole-file floors, translation against source. Measured on the library
# (evals/coverage_survey.py, 2026-12-10): complete translations from this
# pipeline have 55-89% of the source's cue count (merging lowers it) and
# 72-114% of its text; translations with large parts missing had 13-33% and
# 14-47%. The floors sit between the two groups.
DEFAULT_MIN_TEXT_RATIO = 0.55
DEFAULT_MIN_CUE_RATIO = 0.40
# Windows with less source text than this are too quiet to judge.
MIN_WINDOW_SOURCE_CHARS = 200


def text_length(text: str) -> int:
    """Letters and digits only, so punctuation and markup do not count."""
    stripped = _MARKERS.sub('', _TAGS.sub('', text))
    return sum(1 for ch in stripped if ch.isalnum())


def is_sdh_only(text: str) -> bool:
    """True when a cue holds only hearing-impaired descriptions or music marks."""
    stripped = _TAGS.sub('', text)
    if _SDH_MUSIC.search(stripped):
        # Lyrics between music notes are skipped in SDH-remove mode as well.
        return True
    stripped = _SDH_BRACKETS.sub('', stripped)
    return _SDH_LEFTOVER.sub('', stripped) == ''


def analyze_coverage(source, translation, start=None, end=None, gap_min=DEFAULT_GAP_MIN,
                     min_pct=DEFAULT_MIN_PCT, keep_sdh=False, tolerance_ms=DEFAULT_TOLERANCE_MS,
                     window_ms=DEFAULT_WINDOW_MS, thin_ratio=DEFAULT_THIN_RATIO,
                     min_text_ratio=DEFAULT_MIN_TEXT_RATIO, min_cue_ratio=DEFAULT_MIN_CUE_RATIO):
    """Compare translated cues against source cues; see module docstring."""
    in_range = [
        sub for sub in source
        if (start is None or sub.index >= start) and (end is None or sub.index <= end)
    ]

    intervals = sorted((sub.start_ms, sub.end_ms) for sub in translation)
    starts = [interval[0] for interval in intervals]
    # Longest end seen so far, so one bisect answers "does anything overlap".
    max_end = []
    running = -1
    for _start, cue_end in intervals:
        running = max(running, cue_end)
        max_end.append(running)

    def covered(sub):
        position = bisect.bisect_left(starts, sub.end_ms + tolerance_ms)
        return position > 0 and max_end[position - 1] > sub.start_ms - tolerance_ms

    required = 0
    covered_count = 0
    gaps = []
    run = []

    def close_run():
        if len(run) >= gap_min:
            gaps.append({
                'start': run[0].index,
                'end': run[-1].index,
                'count': len(run),
                'start_time': ms_to_timecode(run[0].start_ms),
                'end_time': ms_to_timecode(run[-1].end_ms),
                'start_ms': run[0].start_ms,
                'end_ms': run[-1].end_ms,
            })
        run.clear()

    for sub in in_range:
        if not keep_sdh and is_sdh_only(sub.text):
            continue
        required += 1
        if covered(sub):
            covered_count += 1
            close_run()
        else:
            run.append(sub)
    close_run()

    pct = round(100.0 * covered_count / required, 1) if required else 100.0

    # Text volume per window of running time, source against translation.
    required_subs = [sub for sub in in_range if keep_sdh or not is_sdh_only(sub.text)]
    thin = []
    source_chars = sum(text_length(sub.text) for sub in required_subs)
    translation_chars = 0
    translation_cues = 0
    if required_subs:
        origin = required_subs[0].start_ms
        last_end = max(sub.end_ms for sub in required_subs)
        buckets = {}
        for sub in required_subs:
            buckets.setdefault((sub.start_ms - origin) // window_ms, [0, 0])[0] += text_length(sub.text)
        for sub in translation:
            if sub.end_ms < origin - tolerance_ms or sub.start_ms > last_end + tolerance_ms:
                continue
            translation_cues += 1
            length = text_length(sub.text)
            translation_chars += length
            position = max(0, sub.start_ms - origin) // window_ms
            buckets.setdefault(position, [0, 0])[1] += length
        for position in sorted(buckets):
            source_len, translated_len = buckets[position]
            if source_len >= MIN_WINDOW_SOURCE_CHARS and translated_len < thin_ratio * source_len:
                window_start = origin + position * window_ms
                thin.append({
                    'start_ms': window_start,
                    'end_ms': min(window_start + window_ms, last_end),
                    'start_time': ms_to_timecode(window_start),
                    'end_time': ms_to_timecode(min(window_start + window_ms, last_end)),
                    'source_chars': source_len,
                    'translation_chars': translated_len,
                    'ratio': round(translated_len / source_len, 2),
                })
    text_ratio = round(translation_chars / source_chars, 2) if source_chars else 1.0
    cue_ratio = round(translation_cues / required, 2) if required else 1.0

    reasons = []
    if gaps:
        reasons.append('gaps')
    if pct < min_pct:
        reasons.append('low_coverage')
    if thin:
        reasons.append('thin_stretches')
    if text_ratio < min_text_ratio:
        reasons.append('low_text_volume')
    if cue_ratio < min_cue_ratio:
        reasons.append('low_cue_count')

    return {
        'complete': not reasons,
        'reasons': reasons,
        'translation_cues': translation_cues,
        'cue_ratio': cue_ratio,
        'source_chars': source_chars,
        'translation_chars': translation_chars,
        'text_ratio': text_ratio,
        'thin_stretches': thin,
        'source_cues': len(in_range),
        'required_cues': required,
        'covered_cues': covered_count,
        'coverage_pct': pct,
        'first_missing': gaps[0]['start'] if gaps else None,
        'range_start_ms': in_range[0].start_ms if in_range else None,
        'range_end_ms': in_range[-1].end_ms if in_range else None,
        'range_start_time': ms_to_timecode(in_range[0].start_ms) if in_range else None,
        'range_end_time': ms_to_timecode(in_range[-1].end_ms) if in_range else None,
        'gaps': gaps,
    }


def sort_and_dedupe(cues):
    """
    Order cues by start time and drop re-translated duplicates (same timing),
    keeping the newest. Needed after an agent appended a gap fill to the draft.

    Returns (cues, changed).
    """
    newest = {}
    for position, sub in enumerate(cues):
        newest[(sub.start_ms, sub.end_ms)] = position
    kept = [sub for position, sub in enumerate(cues) if newest[(sub.start_ms, sub.end_ms)] == position]
    ordered = sorted(kept, key=lambda sub: (sub.start_ms, sub.end_ms))
    changed = len(ordered) != len(cues) or any(a is not b for a, b in zip(ordered, cues))
    return ordered, changed


def write_draft(cues, path):
    """Write a draft the way agents append to it: UTF-8, LF, blank line after each cue."""
    with open(path, 'w', encoding='utf-8', newline='') as handle:
        for sub in cues:
            handle.write(f"{sub.index}\n{ms_to_timecode(sub.start_ms)} --> {ms_to_timecode(sub.end_ms)}\n")
            handle.write(sub.text.rstrip('\n') + '\n\n')


def main():
    parser = argparse.ArgumentParser(description='Check that a translated SRT covers its source SRT')
    parser.add_argument('source', help='Source SRT (authority for what must be translated)')
    parser.add_argument('translation', help='Translated SRT (draft or final output)')
    parser.add_argument('--start', type=int, help='First source cue index to check (inclusive)')
    parser.add_argument('--end', type=int, help='Last source cue index to check (inclusive)')
    parser.add_argument('--gap-min', type=int, default=DEFAULT_GAP_MIN,
                        help=f'Consecutive missing dialogue cues that count as a gap (default {DEFAULT_GAP_MIN})')
    parser.add_argument('--min-pct', type=float, default=DEFAULT_MIN_PCT,
                        help=f'Minimum share of dialogue cues covered (default {DEFAULT_MIN_PCT})')
    parser.add_argument('--tolerance-ms', type=int, default=DEFAULT_TOLERANCE_MS,
                        help=f'Timing slack when matching cues (default {DEFAULT_TOLERANCE_MS})')
    parser.add_argument('--thin-ratio', type=float, default=DEFAULT_THIN_RATIO,
                        help=f'A 5-minute window with less translated text than this share of the source text is thin (default {DEFAULT_THIN_RATIO})')
    parser.add_argument('--min-text-ratio', type=float, default=DEFAULT_MIN_TEXT_RATIO,
                        help=f'Minimum translated text against source text for the whole file (default {DEFAULT_MIN_TEXT_RATIO})')
    parser.add_argument('--min-cue-ratio', type=float, default=DEFAULT_MIN_CUE_RATIO,
                        help=f'Minimum translated cue count against source dialogue cues (default {DEFAULT_MIN_CUE_RATIO})')
    parser.add_argument('--keep-sdh', action='store_true',
                        help='SDH-only source cues must be translated too')
    parser.add_argument('--sort', action='store_true',
                        help='First sort the translation by start time and drop duplicate cues, in place')
    parser.add_argument('--field', help='Print only this field of the report (empty line for null)')
    parser.add_argument('--compact', action='store_true', help='Print the report as one line of JSON')
    parser.add_argument('--summary-line', action='store_true',
                        help='Print "complete first_missing gap_end covered required pct" ("-" for no gap)')
    args = parser.parse_args()

    source, source_errors = parse_srt_file(args.source)
    if not source:
        print(json.dumps({'error': f'No cues in source: {args.source}', 'parse_errors': source_errors}))
        sys.exit(2)

    translation = []
    if Path(args.translation).is_file():
        translation, _errors = parse_srt_file(args.translation)
        if args.sort and translation:
            translation, changed = sort_and_dedupe(translation)
            if changed:
                write_draft(translation, args.translation)

    report = analyze_coverage(
        source, translation, start=args.start, end=args.end, gap_min=args.gap_min,
        min_pct=args.min_pct, keep_sdh=args.keep_sdh, tolerance_ms=args.tolerance_ms,
        thin_ratio=args.thin_ratio, min_text_ratio=args.min_text_ratio,
        min_cue_ratio=args.min_cue_ratio,
    )

    if args.summary_line:
        first_gap = report['gaps'][0] if report['gaps'] else None
        print(
            'true' if report['complete'] else 'false',
            first_gap['start'] if first_gap else '-',
            first_gap['end'] if first_gap else '-',
            report['covered_cues'], report['required_cues'], report['coverage_pct'],
        )
    elif args.compact:
        print(json.dumps(report, separators=(',', ':')))
    elif args.field:
        value = report.get(args.field)
        if isinstance(value, bool):
            print('true' if value else 'false')
        else:
            print('' if value is None else value)
    else:
        print(json.dumps(report, indent=2))
    sys.exit(0 if report['complete'] else 1)


if __name__ == '__main__':
    main()
