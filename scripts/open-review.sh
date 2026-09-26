#!/usr/bin/env bash
set -euo pipefail

url="http://127.0.0.1:33263"
host="software@100.64.0.7"

ready() {
  curl --silent --show-error --fail --max-time 4 "$url/api/system" \
    | python3 -c 'import json,sys; value=json.load(sys.stdin); sys.exit(0 if isinstance(value.get("worker"),dict) else 1)' \
    >/dev/null 2>&1
}

if ! ready; then
  ssh -fN -o BatchMode=yes -o ConnectTimeout=6 \
    -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 \
    -o ServerAliveCountMax=3 \
    -L 127.0.0.1:33263:127.0.0.1:33263 "$host"
  for attempt in 1 2 3 4 5 6 7 8 9 10; do
    if ready; then break; fi
    sleep 0.5
  done
fi

if ! ready; then
  printf 'Vesta did not respond through the SSH tunnel. Check the compute host service.\n' >&2
  exit 1
fi

printf 'Vesta review: %s/review\nBenchmark results: %s/benchmarks\n' "$url" "$url"
if [[ "${1:-}" != "--no-open" ]]; then
  if command -v open >/dev/null 2>&1; then
    open "$url/review"
  elif command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$url/review"
  fi
fi
