#!/bin/sh
# Written by Ymer Factory. The same script runs in Ymer and in your CI.
set -eu
. .ymer-ci/node-modules.sh
echo "Type checking with tsc."
node node_modules/typescript/bin/tsc --noEmit -p .
echo "TypeScript OK."
