#!/usr/bin/env bash
set -euo pipefail

if (($# == 0)); then
  echo "usage: retry-pull.sh <pull command> [args...]" >&2
  exit 2
fi

for attempt in 1 2 3; do
  if "$@"; then
    exit 0
  else
    status=$?
  fi
  if ((attempt == 3)); then
    echo "Image pull failed after $attempt attempts." >&2
    exit "$status"
  fi
  delay=$((attempt * 15))
  echo "Image pull failed (attempt $attempt of 3); retrying in ${delay}s." >&2
  sleep "$delay"
done
