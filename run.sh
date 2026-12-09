#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
PORT="${PORT:-33263}"
SLOT="${SLOT:-2018-03-11.16-20-00}"
ROOT="${BEHAVIOR_SITE_MAP_ROOT:-runtime/meva}"
MODEL="person-detect/yolo26s.pt"
# The 13 usable outdoor cameras (about 2 GB). Override with CAMERAS=G336,G341,G436 for the small 3-camera set.
CAMERAS="${CAMERAS:-G300,G301,G328,G336,G339,G340,G341,G424,G436,G505,G506,G509,G638}"
URL="http://127.0.0.1:${PORT}/site-map"
# Local development binds loopback only. Production enables Tailscale auth instead.
export VESTA_DEV_NO_AUTH="${VESTA_DEV_NO_AUTH:-1}"
# macOS has no CUDA, so run YOLO on MPS and skip the CUDA requirement.
if [ "$(uname)" = Darwin ]; then
  export REQUIRE_GPU="${REQUIRE_GPU:-0}"
  export BEHAVIOR_YOLO_DEVICE="${BEHAVIOR_YOLO_DEVICE:-mps}"
fi

uv sync --quiet --frozen --extra host

# The fetcher skips files that already exist, so an older 3-camera download is reused and only topped up.
need_fetch=0
[ -f "$ROOT/slots/$SLOT/slot.json" ] || need_fetch=1
for cam in ${CAMERAS//,/ }; do
  grep -q "\"$cam\"" "$ROOT/slots/$SLOT/slot.json" 2>/dev/null || need_fetch=1
done
if [ "$need_fetch" = 1 ]; then
  echo "Fetching MEVA slot $SLOT cameras $CAMERAS (about 2 GB for the full set, first run only)."
  uv run --frozen python -m evaluation.meva_slot --slot "$SLOT" --cameras "$CAMERAS" --root "$ROOT"
fi

need_tracks=0
[ -f "$ROOT/slots/$SLOT/tracks.json" ] || need_tracks=1
for cam in ${CAMERAS//,/ }; do
  grep -q "\"$cam\":{" "$ROOT/slots/$SLOT/tracks.json" 2>/dev/null || need_tracks=1
done
if [ "$need_tracks" = 1 ]; then
  if [ ! -f "$MODEL" ]; then
    echo "Skipping tracks: $MODEL is missing. The map works without tracks."
  else
    echo "Building person tracks for $SLOT (first run only)."
    BEHAVIOR_YOLO_MODEL="$MODEL" uv run --frozen python -m evaluation.site_tracks --slot "$SLOT" --root "$ROOT"
  fi
fi

echo "Starting Vesta review at http://127.0.0.1:${PORT}/review"
uv run --frozen --extra host gunicorn --bind "127.0.0.1:${PORT}" --workers 1 --threads 8 --timeout 360 'behavior:create_app()' &
SERVER_PID=$!
# Background jobs inherit SIGINT as ignored, so Ctrl-C is relayed as TERM.
trap 'kill -TERM "$SERVER_PID" 2>/dev/null || true' INT TERM

for _ in $(seq 1 60); do
  if curl -fsS -o /dev/null "$URL" 2>/dev/null; then
    break
  fi
  if ! kill -0 "$SERVER_PID" 2>/dev/null; then
    echo "Server exited before it became ready." >&2
    exit 1
  fi
  sleep 0.5
done
if ! curl -fsS -o /dev/null "$URL" 2>/dev/null; then
  echo "Server did not answer at $URL within 30 seconds." >&2
  kill "$SERVER_PID" 2>/dev/null || true
  exit 1
fi

echo "Vesta site map: $URL"
echo "Vesta review:   http://127.0.0.1:${PORT}/review"
if [ "${NO_BROWSER:-0}" != 1 ]; then
  if [ "$(uname)" = Darwin ]; then
    open "$URL" || true
  elif command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$URL" >/dev/null 2>&1 || true
  fi
fi

status=0
wait "$SERVER_PID" || status=$?
exit "$status"
