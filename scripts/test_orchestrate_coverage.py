#!/usr/bin/env python3
"""
End-to-end tests for the orchestrator's translation completeness guard.

A fake `codex` on PATH stands in for the agent. It can translate everything,
stop early after a number of cues (the failure seen in production: the agent
reports "incomplete" and exits 0), or stop making progress altogether.
"""

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from check_coverage import analyze_coverage
from srt_utils import parse_srt_file

ROOT = Path(__file__).resolve().parents[1]
ORCHESTRATOR = ROOT / "scripts" / "orchestrate.sh"
EXIT_PARTIAL = 3

FAKE_CODEX = r'''#!/usr/bin/env python3
"""Fake codex CLI for tests. Behaviour comes from FAKE_CODEX_MODE."""
import json, os, re, shutil, sys
from pathlib import Path

args = sys.argv[1:]
last_message = args[args.index("--output-last-message") + 1] if "--output-last-message" in args else None
prompt = sys.stdin.read()
state = Path(os.environ["FAKE_CODEX_STATE"])
calls_file = state / "calls.json"
calls = json.loads(calls_file.read_text()) if calls_file.exists() else []
mode = os.environ.get("FAKE_CODEX_MODE", "full")
message = "Done."

task = re.search(r"Translate cues (\d+) through (\d+)", prompt)
if task:
    first, last = int(task.group(1)), int(task.group(2))
    source = re.search(r"- Source SRT: (.+)", prompt).group(1).strip()
    draft = Path(re.search(r"- Output SRT \(write here\): (.+)", prompt).group(1).strip())
    context_dir = Path(re.search(r"- Batch context dir: (.+)", prompt).group(1).strip())
    calls.append({"kind": "translate", "start": first, "end": last, "source": source})

    limit = last
    if mode.startswith("quit:"):
        limit = min(last, first + int(mode.split(":")[1]) - 1)
    elif mode.startswith("stall_after:"):
        # Translate N cues in the first call, then nothing at all.
        translate_calls = [c for c in calls if c["kind"] == "translate"]
        limit = min(last, first + int(mode.split(":")[1]) - 1) if len(translate_calls) == 1 else first - 1

    blocks = re.split(r"\n\s*\n", Path(source).read_text(encoding="utf-8-sig").strip())
    with draft.open("a", encoding="utf-8") as out:
        for block in blocks:
            lines = block.splitlines()
            index = int(lines[0])
            if first <= index <= limit:
                out.write(f"{lines[0]}\n{lines[1]}\nVertaling {index}.\n\n")
    if limit >= first:
        context_dir.mkdir(parents=True, exist_ok=True)
        (context_dir / f"batch{(limit - 1) // 200 + 1}_context.md").write_text(f"# Context up to cue {limit}\n")
    if limit < last:
        message = f"The translation is **incomplete**. Cues {limit + 1}-{last} remain untranslated."
else:
    calls.append({"kind": "post"})
    work = Path(os.environ["FAKE_CODEX_WORK"])
    draft = work / "draft.nl.srt"
    if draft.exists():
        shutil.copy(draft, work / "merged.nl.srt")
        if "Phase 7" in prompt:
            output = Path(os.environ["FAKE_CODEX_OUTPUT"])
            if mode == "lossy_post":
                blocks = re.split(r"\n\s*\n", draft.read_text(encoding="utf-8").strip())
                output.write_text("\n\n".join(blocks[:100]) + "\n", encoding="utf-8")
            else:
                shutil.copy(draft, output)

calls_file.write_text(json.dumps(calls))
if last_message:
    Path(last_message).write_text(message)
print(message)
'''


def timecode(ms):
    hours, rest = divmod(ms, 3600000)
    minutes, rest = divmod(rest, 60000)
    seconds, millis = divmod(rest, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def write_source(path, count):
    blocks = [
        f"{i}\n{timecode(i * 3000)} --> {timecode(i * 3000 + 2000)}\nLine number {i}.\n"
        for i in range(1, count + 1)
    ]
    path.write_text("\n".join(blocks), encoding="utf-8")


class Pipeline:
    def __init__(self, tmp_path, cues):
        self.tmp = tmp_path
        self.video = tmp_path / "media" / "Test Film (2026).mkv"
        self.video.parent.mkdir()
        self.video.write_bytes(b"not a real video")
        self.source = tmp_path / "media" / "Test Film (2026).en.srt"
        write_source(self.source, cues)
        self.output = tmp_path / "out" / "output.nl.srt"
        self.output.parent.mkdir()
        self.logs = tmp_path / "logs"
        self.work = self.logs / "work_Test Film (2026)"
        self.state = tmp_path / "state"
        self.state.mkdir()
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        fake = bin_dir / "codex"
        fake.write_text(FAKE_CODEX)
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        self.bin_dir = bin_dir

    def run(self, mode, *extra, env=None):
        environment = dict(os.environ)
        environment.update({
            "PATH": f"{self.bin_dir}:{environment['PATH']}",
            "LOG_DIR": str(self.logs),
            "HEARTBEAT_INTERVAL": "1",
            "FAKE_CODEX_MODE": mode,
            "FAKE_CODEX_STATE": str(self.state),
            "FAKE_CODEX_WORK": str(self.work),
            "FAKE_CODEX_OUTPUT": str(self.output),
        })
        environment.update(env or {})
        return subprocess.run(
            ["bash", str(ORCHESTRATOR), str(self.video), "--source-srt", str(self.source),
             "--source-language", "English", "--source-ready", "--output-srt", str(self.output),
             "--agent", "codex", *extra],
            cwd=self.tmp, env=environment, text=True, capture_output=True, timeout=120,
        )

    def calls(self, kind="translate"):
        calls_file = self.state / "calls.json"
        if not calls_file.exists():
            return []
        return [call for call in json.loads(calls_file.read_text()) if call["kind"] == kind]

    def output_report(self):
        source, _ = parse_srt_file(str(self.source))
        translated, _ = parse_srt_file(str(self.output))
        return analyze_coverage(source, translated)


@pytest.fixture
def pipeline(tmp_path):
    return Pipeline(tmp_path, cues=500)


def test_complete_translation_passes_in_one_invocation(pipeline):
    result = pipeline.run("full")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "═══ Pipeline complete ═══" in result.stdout
    assert len(pipeline.calls()) == 1
    assert pipeline.output_report()["complete"] is True


def test_agent_that_stops_early_is_reinvoked_until_the_source_is_covered(pipeline):
    result = pipeline.run("quit:81")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Agent stopped early" in result.stdout
    assert "═══ Pipeline complete ═══" in result.stdout
    calls = pipeline.calls()
    assert len(calls) == 7  # 500 cues at 81 per invocation
    assert [call["start"] for call in calls[:3]] == [1, 82, 163]
    report = pipeline.output_report()
    assert report["complete"] is True
    assert report["covered_cues"] == 500


def test_agent_that_stops_making_progress_ends_as_partial_without_output(pipeline):
    result = pipeline.run("stall_after:81")

    assert result.returncode == EXIT_PARTIAL, result.stdout + result.stderr
    assert "Pipeline complete (PARTIAL — translation incomplete)" in result.stdout
    assert "═══ Pipeline complete ═══" not in result.stdout
    assert not pipeline.output.exists()
    assert pipeline.calls("post") == []
    assert len(pipeline.calls()) == 3  # first call, then two stalled ones

    coverage_lines = [line for line in result.stdout.splitlines() if " COVERAGE {" in line]
    report = json.loads(coverage_lines[-1].split(" COVERAGE ", 1)[1])
    assert report["complete"] is False
    assert report["covered_cues"] == 81
    assert report["gaps"][0]["start"] == 82
    assert report["gaps"][0]["end"] == 500
    assert (pipeline.work / "draft.nl.srt").exists()


def test_output_that_lost_cues_in_post_processing_ends_as_partial(pipeline):
    result = pipeline.run("lossy_post")

    assert result.returncode == EXIT_PARTIAL, result.stdout + result.stderr
    assert "Pipeline complete (PARTIAL — output does not cover the source)" in result.stdout
    assert "═══ Pipeline complete ═══" not in result.stdout


def test_resume_continues_from_what_the_draft_covers(pipeline):
    first = pipeline.run("stall_after:81")
    assert first.returncode == EXIT_PARTIAL
    (pipeline.state / "calls.json").unlink()

    second = pipeline.run("full", "--resume")

    assert second.returncode == 0, second.stdout + second.stderr
    calls = pipeline.calls()
    assert calls[0]["start"] == 82
    assert pipeline.output_report()["covered_cues"] == 500


def test_new_run_discards_the_draft_of_an_earlier_run(pipeline):
    first = pipeline.run("stall_after:81")
    assert first.returncode == EXIT_PARTIAL
    (pipeline.state / "calls.json").unlink()

    second = pipeline.run("full")

    assert second.returncode == 0, second.stdout + second.stderr
    assert "Discarding draft from an earlier run" in second.stdout
    assert pipeline.calls()[0]["start"] == 1


def test_max_batches_limits_what_must_be_covered(pipeline):
    result = pipeline.run("full", "--max-batches", "1")

    assert result.returncode == 0, result.stdout + result.stderr
    calls = pipeline.calls()
    assert (calls[0]["start"], calls[0]["end"]) == (1, 200)


def test_source_ready_checkpoint_has_no_terminology_from_another_film(pipeline):
    pipeline.run("full", "--keep-work")

    checkpoint = (pipeline.logs / "Test Film (2026)_checkpoint.md").read_text()
    assert "Gorbatsjov" not in checkpoint
    assert "Gorbatsjov" not in ORCHESTRATOR.read_text()


def test_prompt_demands_a_coverage_proof_from_the_agent():
    source = ORCHESTRATOR.read_text()

    assert "check_coverage.py" in source
    assert "Completeness is the first requirement" in source


class TestOnScreenText:
    """--source-ready (the sidecar's mode) must still look for on-screen text."""

    def foreign(self, pipeline):
        # The same 40 cues in "Spanish", plus two captions the English file lacks.
        blocks = [
            f"{i}\n{timecode(i * 3000)} --> {timecode(i * 3000 + 2000)}\nLínea número {i}.\n"
            for i in range(1, 41)
        ]
        blocks.append(f"41\n{timecode(200000)} --> {timecode(203000)}\nMADRID, 1936\n")
        blocks.append(f"42\n{timecode(300000)} --> {timecode(303000)}\nTRES AÑOS DESPUÉS\n")
        path = pipeline.tmp / "foreign.es.srt"
        path.write_text("\n".join(blocks), encoding="utf-8")
        return path

    def test_title_cards_are_merged_into_a_work_copy_and_the_source_is_untouched(self, tmp_path):
        pipeline = Pipeline(tmp_path, cues=40)
        original = pipeline.source.read_text()

        result = pipeline.run("full", "--stop-after-translation", "--foreign-srt", str(self.foreign(pipeline)))

        assert result.returncode == 0, result.stdout[-2000:]
        assert "Title cards merged: 2" in result.stdout
        assert pipeline.source.read_text() == original
        working = pipeline.work / "source_with_title_cards.en.srt"
        text = working.read_text()
        assert '[TITLE CARD: "MADRID, 1936"]' in text
        assert '[TITLE CARD: "TRES AÑOS DESPUÉS"]' in text
        # The agent was pointed at the copy, so it sees the title cards.
        assert pipeline.calls()[0]["source"] == str(working)

    def test_without_a_foreign_subtitle_the_original_source_is_used(self, tmp_path):
        pipeline = Pipeline(tmp_path, cues=40)

        result = pipeline.run("full", "--stop-after-translation")

        assert result.returncode == 0, result.stdout[-2000:]
        assert "Title cards skipped: no IMDb ID found" in result.stdout
        assert pipeline.calls()[0]["source"] == str(pipeline.source)
        assert not (pipeline.work / "source_with_title_cards.en.srt").exists()


def test_checkpoint_values_are_written_as_data_not_as_perl_code(tmp_path):
    """A path or title with Perl metacharacters must land in the checkpoint as is."""
    marker = tmp_path / "executed"
    nasty = f'x@{{[ system("touch {marker}") ]}} $HOME }} {{ \\1 &'
    checkpoint = tmp_path / "checkpoint.md"
    checkpoint.write_text("# Checkpoint\n- **Source:** old\n- **Other:** keep\n")
    text = ORCHESTRATOR.read_text()
    start = text.index("checkpoint_set() {")
    function = text[start:text.index("\n}\n", start) + 3]
    subprocess.run(
        ["bash", "-c", function + '\ncheckpoint_set "Source" "$NASTY"'],
        env={**os.environ, "CHECKPOINT_FILE": str(checkpoint), "NASTY": nasty}, check=True,
    )
    assert not marker.exists()
    assert checkpoint.read_text() == f"# Checkpoint\n- **Source:** {nasty}\n- **Other:** keep\n"


def test_script_exits_on_the_line_that_calls_main():
    """An edit to the script during a run must not be read as code after main returns."""
    last = [line for line in ORCHESTRATOR.read_text().splitlines() if line.strip()][-1]
    assert last == 'main "$@"; exit $?'
