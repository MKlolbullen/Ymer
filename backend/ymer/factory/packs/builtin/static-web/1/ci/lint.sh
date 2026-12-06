#!/bin/sh
# Written by Ymer Factory. The same script runs in Ymer and in your CI.
set -eu
find . -type f \( -name '*.js' -o -name '*.mjs' \) -not -path './node_modules/*' -not -path './.ymer-ci/*' | sort | while IFS= read -r f; do
  node --check "$f" || { echo "Syntax error in $f"; exit 1; }
done
echo "JavaScript syntax OK."
