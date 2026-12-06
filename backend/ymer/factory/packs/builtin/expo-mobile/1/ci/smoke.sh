#!/bin/sh
# Written by Ymer Factory. The same script runs in Ymer and in your CI.
set -eu
. .ymer-ci/node-modules.sh
# Render the root component once, the way the app starts, and fail on errors.
node node_modules/jest/bin/jest.js --ci --cacheDirectory "${TMPDIR:-/tmp}/ymer-jest" \
  --testMatch "<rootDir>/.ymer-ci/app-smoke.test.js"
