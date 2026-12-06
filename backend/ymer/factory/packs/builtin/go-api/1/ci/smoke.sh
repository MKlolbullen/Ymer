#!/bin/sh
# Written by Ymer Factory. The same script runs in Ymer and in your CI.
# Starts the server and waits for GET /health to answer 200.
set -eu
. .ymer-ci/go-env.sh
out="${GOTMPDIR:-/tmp}"
go build -o "$out/server" ./cmd/server
port=18080
data="$out/smoke-data.json"
rm -f "$data"
PORT=$port DATA_FILE="$data" "$out/server" >"$out/server.log" 2>&1 &
pid=$!
trap 'kill $pid 2>/dev/null || true' EXIT
i=0
while [ $i -lt 50 ]; do
  if ! kill -0 $pid 2>/dev/null; then
    echo "The server stopped:"; cat "$out/server.log"; exit 1
  fi
  if curl -fsS "http://127.0.0.1:$port/health" >"$out/health.json" 2>/dev/null; then
    echo "GET /health: $(cat "$out/health.json")"
    grep -q '"ok"' "$out/health.json" || { echo "/health did not say ok."; exit 1; }
    exit 0
  fi
  i=$((i + 1))
  sleep 0.2
done
echo "The server did not answer GET /health on port $port:"; cat "$out/server.log"; exit 1
