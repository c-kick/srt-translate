#!/usr/bin/env bash
# Compare Codex models on the translation phase (Phase 2) of one subtitle.
#
# Runs orchestrate.sh --stop-after-translation once per model, each in its own
# log/work directory, then prints a table (bench_summary.py).
#
# Usage:
#   evals/bench_codex_models.sh VIDEO SOURCE_SRT OUT_DIR BATCHES MODEL[:EFFORT]...
#
# Example (first 600 cues, three models, two at a time):
#   JOBS=2 evals/bench_codex_models.sh film.mkv film.en.srt /tmp/bench 3 \
#       gpt-6.2-sol gpt-6.2-astra:high gpt-6.1-sol
#
# Uses the Codex account of the current user; every run spends quota.
set -euo pipefail

[[ $# -ge 5 ]] || { sed -n '2,14p' "$0"; exit 1; }
VIDEO="$1"; SOURCE="$2"; OUT_DIR="$3"; BATCHES="$4"; shift 4
SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
JOBS="${JOBS:-3}"
mkdir -p "$OUT_DIR"

run_one() {
    local spec="$1" model effort dir started status=0
    model="${spec%%:*}"
    effort=""
    [[ "$spec" == *:* ]] && effort="${spec#*:}"
    dir="${OUT_DIR}/${model}${effort:+-$effort}"
    rm -rf "$dir"; mkdir -p "$dir/logs"
    local args=("$VIDEO" --source-srt "$SOURCE" --source-language English --source-ready
        --output-srt "$dir/output.nl.srt" --agent codex --model-translation "$model"
        --max-batches "$BATCHES" --stop-after-translation --keep-work)
    [[ -n "$effort" ]] && args+=(--effort "$effort")
    started=$SECONDS
    LOG_DIR="$dir/logs" "$SKILL_DIR/scripts/orchestrate.sh" "${args[@]}" >"$dir/run.log" 2>&1 || status=$?
    printf '{"model":"%s","effort":"%s","exit":%d,"seconds":%d}\n' \
        "$model" "${effort:-config}" "$status" "$(( SECONDS - started ))" >"$dir/result.json"
    echo "finished ${spec}: exit ${status}, $(( SECONDS - started ))s"
}

for spec in "$@"; do
    while [[ "$(jobs -rp | wc -l)" -ge "$JOBS" ]]; do wait -n || true; done
    run_one "$spec" &
done
wait

python3 "$SKILL_DIR/evals/bench_summary.py" "$SOURCE" "$OUT_DIR"
