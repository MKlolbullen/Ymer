#!/bin/sh
# Written by Ymer Factory. The same script runs in Ymer and in your CI.
set -eu
. .ymer-ci/node-modules.sh
[ -d app ] || { echo "app/ (the pages) is missing."; exit 1; }
node node_modules/next/dist/bin/next build $next_build_flags
