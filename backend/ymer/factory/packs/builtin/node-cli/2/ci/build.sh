#!/bin/sh
# Written by Ymer Factory. The same script runs in Ymer and in your CI.
set -eu
node .ymer-ci/package-check.mjs
