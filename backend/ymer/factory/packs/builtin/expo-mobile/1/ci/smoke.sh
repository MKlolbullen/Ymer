#!/bin/sh
# Written by Ymer Factory. The same script runs in Ymer and in your CI.
set -eu
. .ymer-ci/node-modules.sh
# Render the root component once, the way the app starts, and fail on errors.
node node_modules/jest/bin/jest.js --ci --cacheDirectory "${TMPDIR:-/tmp}/ymer-jest" \
  --testMatch "<rootDir>/.ymer-ci/app-smoke.test.js" --testPathIgnorePatterns /node_modules/ \
  --json --outputFile "${TMPDIR:-/tmp}/ymer-smoke.json"
# Jest passes when it finds no test at all; the smoke test must have run.
node -e "const r = require(process.argv[1]); if (!r.numTotalTests) { console.log('The smoke test did not run.'); process.exit(1); }" \
  "${TMPDIR:-/tmp}/ymer-smoke.json"
