#!/usr/bin/env python3
"""The VAD audio cache must not land in /tmp (RAM on tmpfs hosts)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import vad_timing_check
from test_orchestrate_coverage import ORCHESTRATOR


def test_cache_goes_to_the_directory_the_orchestrator_names(tmp_path, monkeypatch):
    video = tmp_path / "film.mkv"
    video.write_bytes(b"x")
    (tmp_path / "work").mkdir()
    monkeypatch.setenv("SRT_AUDIO_CACHE_DIR", str(tmp_path / "work"))

    path = Path(vad_timing_check.get_cache_path(str(video)))

    assert path.parent == tmp_path / "work"
    assert path.name.startswith("vad_audio_") and path.suffix == ".wav"


def test_cache_defaults_to_disk_backed_var_tmp_not_tmp(tmp_path, monkeypatch):
    video = tmp_path / "film.mkv"
    video.write_bytes(b"x")
    monkeypatch.delenv("SRT_AUDIO_CACHE_DIR", raising=False)

    assert vad_timing_check.get_cache_path(str(video)).startswith("/var/tmp/")


def test_orchestrator_points_the_cache_at_its_work_dir():
    assert 'export SRT_AUDIO_CACHE_DIR="$WORK_DIR"' in ORCHESTRATOR.read_text()


def test_unwritable_cache_dir_falls_back_instead_of_failing(tmp_path, monkeypatch):
    video = tmp_path / "film.mkv"
    video.write_bytes(b"x")
    monkeypatch.setenv("SRT_AUDIO_CACHE_DIR", str(tmp_path / "does-not-exist"))

    assert not vad_timing_check.get_cache_path(str(video)).startswith(str(tmp_path))
