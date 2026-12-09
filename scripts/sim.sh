#!/usr/bin/env bash
# Simulate the full upload/VLM pipeline on a labeled manifest and score it.
#
#   scripts/sim.sh <label> <vlm-model> <manifest> [ENV=VALUE ...]
#   scripts/sim.sh uca-7b qwen2.5vl:7b datasets/uca-demo/manifest.json BEHAVIOR_VLM_JSON_FALLBACK=1
#
# Starts an isolated loopback experiment server (evaluation/serve.py) on a fresh
# runtime, uploads every manifest clip through evaluation/replay.py, then writes
# predictions, scores and wall time to runs/sim-<label>/. Production data, the
# tailnet identity check and phone alerts are never touched. A score from a small
# development set is a smoke check, not an accuracy claim.
set -euo pipefail
LABEL=$1; MODEL=$2; MANIFEST=$3; shift 3
ROOT=$(cd "$(dirname "$0")/.." && pwd)
RT=$ROOT/runtime/sim-$LABEL; OUT=$ROOT/runs/sim-$LABEL; PORT=${SIM_PORT:-33280}
rm -rf "$RT"; mkdir -p "$RT" "$OUT"
if [ -n "${VESTA_HOST_ENV:-}" ]; then set -a; . "$VESTA_HOST_ENV"; set +a; fi
unset VESTA_NTFY_URL VESTA_NTFY_TOKEN
export BEHAVIOR_TAILSCALE_AUTH=0 VESTA_EXPERIMENT_RUNTIME=$RT \
  BEHAVIOR_EVENT_POLICY=${BEHAVIOR_EVENT_POLICY:-baseline} BEHAVIOR_FOCUS_VIEW=${BEHAVIOR_FOCUS_VIEW:-0} \
  BEHAVIOR_VLM_MODEL=$MODEL "$@"
PY=$ROOT/.venv/bin/python
"$ROOT/.venv/bin/gunicorn" --bind 127.0.0.1:$PORT --workers 1 --threads 4 --timeout 900 \
  --chdir "$ROOT/evaluation" "serve:create_app()" > "$OUT/server.log" 2>&1 &
SERVER=$!; trap 'kill $SERVER 2>/dev/null; wait $SERVER 2>/dev/null' EXIT
for _ in $(seq 60); do curl -sf "http://127.0.0.1:$PORT/api/system" >/dev/null && break; sleep 1; done
cd "$ROOT"
START=$(date +%s)
"$PY" evaluation/replay.py "$MANIFEST" --base-url "http://127.0.0.1:$PORT" --output "$OUT/predictions.json" --timeout 3600 > "$OUT/replay.log" 2>&1
echo "wall_s=$(( $(date +%s) - START ))" > "$OUT/timing.txt"
"$PY" evaluation/evaluate.py "$MANIFEST" "$OUT/predictions.json" > "$OUT/score.json"
"$PY" evaluation/evaluate.py "$MANIFEST" "$OUT/predictions.json" --ignore-action > "$OUT/score-any-action.json"
"$PY" - "$OUT" <<'EOF'
import json, sys
out = sys.argv[1]
for name in ("score.json", "score-any-action.json"):
    d = json.load(open(f"{out}/{name}"))
    print(name, {k: d.get(k) for k in ("true_positive", "false_positive", "false_negative", "precision", "recall", "failed_predictions")})
EOF
mkdir -p "$OUT/candidates"
for V in $("$PY" -c 'import sqlite3,sys;[print(r[0]) for r in sqlite3.connect(sys.argv[1]).execute("SELECT id FROM videos")]' "$RT/behavior.sqlite3" 2>/dev/null); do
  "$PY" -m evaluation.export_candidates "$V" --db "$RT/behavior.sqlite3" --output "$OUT/candidates/$V.json" >/dev/null || true
done
"$PY" -m evaluation.attempt_summary "$OUT/candidates" "$OUT/attempt-summary.json" || true
VLM_URL=${BEHAVIOR_VLM_BASE_URL:-${LLAMACPP_BASE_URL:-http://127.0.0.1:8078}}
curl -s --max-time 5 "${VLM_URL%/v1}/api/ps" > "$OUT/ollama-ps.json" || true
echo DONE > "$OUT/status"
