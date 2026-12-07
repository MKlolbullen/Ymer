#!/bin/sh
# Written by Ymer Factory. The same script runs in Ymer and in your CI.
set -eu
python .ymer-ci/pycheck.py backend
if [ -f frontend/package.json ]; then
  python -c "import json; json.load(open('frontend/package.json'))"
  echo "frontend/package.json is valid JSON."
fi
