#!/bin/sh
# Written by Ymer Factory. The same script runs in Ymer and in your CI.
set -eu
. .ymer-ci/node-modules.sh
node .ymer-ci/app-check.mjs
# Bundle the JavaScript for Android the way a release build does; a broken import or
# syntax error fails here. The native build itself runs in your CI (Gradle, Xcode).
out="${TMPDIR:-/tmp}/ymer-expo-export"
node node_modules/expo/bin/cli export --platform android --output-dir "$out" --no-minify
echo "The Android bundle built."
