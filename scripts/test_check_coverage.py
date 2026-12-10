#!/usr/bin/env python3
"""Tests for check_coverage.py: does a translation cover its source?"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from check_coverage import analyze_coverage, is_sdh_only, sort_and_dedupe
from srt_utils import Subtitle, ms_to_timecode

SCRIPT = Path(__file__).parent / "check_coverage.py"


def cue(index, text="Hello there.", length_ms=2000, spacing_ms=3000):
    start = index * spacing_ms
    return Subtitle(index=index, start_ms=start, end_ms=start + length_ms, text=text)


def source(count):
    return [cue(i) for i in range(1, count + 1)]


def translated(indices):
    return [cue(i, "Hallo daar.") for i in indices]


def write(path, cues):
    blocks = []
    for sub in cues:
        blocks.append(
            f"{sub.index}\n{ms_to_timecode(sub.start_ms)} --> {ms_to_timecode(sub.end_ms)}\n{sub.text}\n"
        )
    path.write_text("\n".join(blocks), encoding="utf-8")
    return path


class TestAnalyzeCoverage:
    def test_full_translation_is_complete(self):
        report = analyze_coverage(source(100), translated(range(1, 101)))
        assert report["complete"] is True
        assert report["gaps"] == []
        assert report["coverage_pct"] == 100.0
        assert report["first_missing"] is None

    def test_agent_that_stopped_early_leaves_a_tail_gap(self):
        report = analyze_coverage(source(1200), translated(range(1, 82)))
        assert report["complete"] is False
        assert report["first_missing"] == 82
        assert report["gaps"][0]["start"] == 82
        assert report["gaps"][0]["end"] == 1200
        assert report["gaps"][0]["count"] == 1119
        assert report["covered_cues"] == 81

    def test_gap_in_the_middle_is_reported_with_times(self):
        done = list(range(1, 201)) + list(range(1201, 1301))
        report = analyze_coverage(source(1300), translated(done))
        assert report["complete"] is False
        assert len(report["gaps"]) == 1
        gap = report["gaps"][0]
        assert (gap["start"], gap["end"]) == (201, 1200)
        assert gap["start_time"] == ms_to_timecode(201 * 3000)
        assert gap["end_time"] == ms_to_timecode(1200 * 3000 + 2000)

    def test_a_few_omitted_cues_are_not_a_gap(self):
        done = [i for i in range(1, 101) if i not in (10, 11, 12, 50)]
        report = analyze_coverage(source(100), translated(done), gap_min=8)
        assert report["complete"] is True
        assert report["covered_cues"] == 96

    def test_many_small_omissions_fail_on_coverage_floor(self):
        done = [i for i in range(1, 101) if i % 2]
        report = analyze_coverage(source(100), translated(done), gap_min=8, min_pct=90.0)
        assert report["gaps"] == []
        assert report["complete"] is False

    def test_merged_cue_covers_every_source_cue_it_spans(self):
        merged = Subtitle(index=1, start_ms=3000, end_ms=10 * 3000 + 2000, text="Alles in een.")
        report = analyze_coverage(source(10), [merged])
        assert report["gaps"] == []
        assert report["covered_cues"] == 10

    def test_sdh_only_source_cues_are_not_required(self):
        src = source(40)
        for sub in src[10:30]:
            sub.text = "[dramatic music]"
        done = list(range(1, 11)) + list(range(31, 41))
        report = analyze_coverage(src, translated(done))
        assert report["complete"] is True
        assert report["required_cues"] == 20

    def test_sdh_cues_are_required_when_sdh_is_kept(self):
        src = source(40)
        for sub in src[10:30]:
            sub.text = "[dramatic music]"
        done = list(range(1, 11)) + list(range(31, 41))
        report = analyze_coverage(src, translated(done), keep_sdh=True)
        assert report["complete"] is False
        assert report["gaps"][0]["count"] == 20

    def test_range_limits_the_check(self):
        report = analyze_coverage(source(1200), translated(range(1, 401)), start=1, end=400)
        assert report["complete"] is True
        report = analyze_coverage(source(1200), translated(range(1, 401)), start=401, end=800)
        assert report["complete"] is False
        assert report["first_missing"] == 401

    def test_retimed_output_still_counts_as_covered(self):
        shifted = [
            Subtitle(index=i, start_ms=i * 3000 + 2200, end_ms=i * 3000 + 2900, text="Verschoven.")
            for i in range(1, 21)
        ]
        report = analyze_coverage(source(20), shifted, tolerance_ms=500)
        assert report["complete"] is True

    def test_empty_translation_is_incomplete(self):
        report = analyze_coverage(source(50), [])
        assert report["complete"] is False
        assert report["first_missing"] == 1
        assert report["coverage_pct"] == 0.0


class TestVolume:
    """Counts and text volume, independent of how well the timing lines up."""

    def test_complete_translation_reports_ratios_near_one(self):
        report = analyze_coverage(source(100), translated(range(1, 101)))
        assert report["translation_cues"] == 100
        assert report["cue_ratio"] == 1.0
        assert 0.8 <= report["text_ratio"] <= 1.2
        assert report["reasons"] == []

    def test_merged_translation_with_all_the_text_is_complete(self):
        # 800 source cues merged in pairs into 400: fewer cues, same text.
        merged = [
            Subtitle(index=i, start_ms=i * 3000, end_ms=(i + 1) * 3000 + 2000, text="Hallo daar. Hallo daar.")
            for i in range(1, 801, 2)
        ]
        report = analyze_coverage(source(800), merged)
        assert report["cue_ratio"] == 0.5
        assert report["complete"] is True

    def test_translation_that_spans_the_time_but_dropped_the_text_is_incomplete(self):
        # One long cue per 20 source cues: every source cue is "covered" by time.
        sparse = [
            Subtitle(index=i, start_ms=i * 3000, end_ms=(i + 19) * 3000 + 2000, text="Kort.")
            for i in range(1, 801, 20)
        ]
        report = analyze_coverage(source(800), sparse)
        assert report["gaps"] == []
        assert report["complete"] is False
        assert "low_text_volume" in report["reasons"]
        assert "low_cue_count" in report["reasons"]
        assert report["thin_stretches"]

    def test_missing_stretch_shows_up_as_thin_even_when_timing_is_shifted(self):
        # Translation retimed by 4 seconds, and nothing between cue 200 and 500.
        done = [i for i in range(1, 801) if not 200 <= i <= 500]
        shifted = [
            Subtitle(index=i, start_ms=i * 3000 + 4000, end_ms=i * 3000 + 6000, text="Hallo daar.")
            for i in done
        ]
        report = analyze_coverage(source(800), shifted)
        assert report["complete"] is False
        assert "thin_stretches" in report["reasons"]
        thin = report["thin_stretches"]
        assert thin[0]["start_ms"] <= 200 * 3000 + 300000
        assert thin[-1]["end_ms"] >= 480 * 3000

    def test_markers_and_tags_do_not_count_as_text(self):
        from check_coverage import text_length
        assert text_length("[SC] <i>Hallo</i> daar...") == text_length("Hallo daar")


class TestSdhDetection:
    @pytest.mark.parametrize("text", ["[door closes]", "(GUNSHOT)", "♪ la la la ♪", "[sighs]\n(laughs)", "♪"])
    def test_sdh_only(self, text):
        assert is_sdh_only(text)

    @pytest.mark.parametrize("text", ["[laughs] You're kidding me.", "Hello.", "JOHN: Hi", "- [sighs]\n- No."])
    def test_dialogue_is_not_sdh_only(self, text):
        assert not is_sdh_only(text)


class TestSortAndDedupe:
    def test_sorted_input_is_unchanged(self):
        cues = translated(range(1, 6))
        result, changed = sort_and_dedupe(cues)
        assert changed is False
        assert [c.start_ms for c in result] == [c.start_ms for c in cues]

    def test_out_of_order_cues_are_sorted_by_start_time(self):
        cues = translated([1, 2, 7, 8, 3, 4])
        result, changed = sort_and_dedupe(cues)
        assert changed is True
        assert [c.index for c in result] == [1, 2, 3, 4, 7, 8]

    def test_retranslated_cue_keeps_the_newest_version(self):
        cues = translated([1, 2, 3])
        again = cue(2, "Nieuwe versie.")
        result, changed = sort_and_dedupe(cues + [again])
        assert changed is True
        assert len(result) == 3
        assert result[1].text == "Nieuwe versie."


class TestCli:
    def test_exit_code_and_json(self, tmp_path):
        src = write(tmp_path / "src.srt", source(100))
        partial = write(tmp_path / "nl.srt", translated(range(1, 31)))
        result = subprocess.run(
            [sys.executable, str(SCRIPT), str(src), str(partial)],
            capture_output=True, text=True,
        )
        assert result.returncode == 1
        report = json.loads(result.stdout)
        assert report["first_missing"] == 31
        assert report["complete"] is False

        full = write(tmp_path / "full.srt", translated(range(1, 101)))
        result = subprocess.run(
            [sys.executable, str(SCRIPT), str(src), str(full)],
            capture_output=True, text=True,
        )
        assert result.returncode == 0
        assert json.loads(result.stdout)["complete"] is True

    def test_missing_translation_file_counts_as_empty(self, tmp_path):
        src = write(tmp_path / "src.srt", source(20))
        result = subprocess.run(
            [sys.executable, str(SCRIPT), str(src), str(tmp_path / "nope.srt")],
            capture_output=True, text=True,
        )
        assert result.returncode == 1
        assert json.loads(result.stdout)["first_missing"] == 1

    def test_field_prints_one_value(self, tmp_path):
        src = write(tmp_path / "src.srt", source(100))
        partial = write(tmp_path / "nl.srt", translated(range(1, 31)))
        result = subprocess.run(
            [sys.executable, str(SCRIPT), str(src), str(partial), "--field", "first_missing"],
            capture_output=True, text=True,
        )
        assert result.stdout.strip() == "31"

    def test_sort_rewrites_out_of_order_draft(self, tmp_path):
        src = write(tmp_path / "src.srt", source(10))
        draft = write(tmp_path / "nl.srt", translated([1, 2, 3, 8, 9, 10, 4, 5, 6, 7]))
        result = subprocess.run(
            [sys.executable, str(SCRIPT), str(src), str(draft), "--sort"],
            capture_output=True, text=True,
        )
        assert result.returncode == 0
        starts = [
            line.split(" --> ")[0] for line in draft.read_text(encoding="utf-8").splitlines() if "-->" in line
        ]
        assert starts == sorted(starts)
        assert draft.read_text(encoding="utf-8").endswith("\n\n")
