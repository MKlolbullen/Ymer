#!/bin/sh
# Written by Ymer Factory. The same script runs in Ymer and in your CI.
# Starts the API and waits for GET /health to answer 200.
set -eu
# Inside the app folder: the sandbox's /tmp cannot load native libraries (SQLite).
out="$PWD/.ymer-tmp/smoke"
mkdir -p "$out"
dotnet build src/App/App.csproj -c Release -nologo -v quiet -o "$out/app"
port=18080
ConnectionStrings__Default="Data Source=$out/smoke.db" ASPNETCORE_URLS="http://127.0.0.1:$port" \
  dotnet "$out/app/App.dll" >"$out/server.log" 2>&1 &
pid=$!
trap 'kill $pid 2>/dev/null || true' EXIT
i=0
while [ $i -lt 100 ]; do
  if ! kill -0 $pid 2>/dev/null; then
    echo "The API stopped:"; cat "$out/server.log"; exit 1
  fi
  if curl -fsS "http://127.0.0.1:$port/health" >"$out/health.json" 2>/dev/null; then
    echo "GET /health: $(cat "$out/health.json")"
    grep -q '"ok"' "$out/health.json" || { echo "/health did not say ok."; exit 1; }
    exit 0
  fi
  i=$((i + 1))
  sleep 0.2
done
echo "The API did not answer GET /health on port $port:"; cat "$out/server.log"; exit 1
