#!/bin/sh
# Written by Ymer Factory. The same script runs in Ymer and in your CI.
# Builds the app, starts it, and checks that / and /api/health answer.
set -eu
. .ymer-ci/node-modules.sh
mkdir -p .ymer-tmp
node node_modules/next/dist/bin/next build $next_build_flags >.ymer-tmp/build.log 2>&1 \
  || { cat .ymer-tmp/build.log; exit 1; }
port=13000
DATABASE_PATH="$PWD/.ymer-tmp/smoke.db" \
  node node_modules/next/dist/bin/next start -p $port -H 127.0.0.1 >.ymer-tmp/server.log 2>&1 &
pid=$!
trap 'kill $pid 2>/dev/null || true' EXIT
node .ymer-ci/http-smoke.mjs "http://127.0.0.1:$port" || { cat .ymer-tmp/server.log; exit 1; }
