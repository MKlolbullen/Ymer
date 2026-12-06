#!/bin/sh
# Written by Ymer Factory. The same script runs in Ymer and in your CI.
set -eu
. .ymer-ci/node-modules.sh
node node_modules/vitest/vitest.mjs run
