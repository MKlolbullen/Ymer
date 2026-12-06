#!/bin/sh
# Written by Ymer Factory. The same script runs in Ymer and in your CI.
set -eu
. .ymer-ci/node-modules.sh
# Start the app on a virtual display and wait for its first window to finish loading.
run=""
if [ -z "${DISPLAY:-}" ]; then
  command -v xvfb-run >/dev/null 2>&1 || { echo "No display and no xvfb-run."; exit 1; }
  run="xvfb-run -a"
fi
$run node_modules/.bin/electron --no-sandbox --disable-gpu --disable-dev-shm-usage \
  .ymer-ci/electron-smoke.mjs
