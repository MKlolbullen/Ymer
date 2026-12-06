#!/bin/sh
# Written by Ymer Factory. The same script runs in Ymer and in your CI.
set -eu
. .ymer-ci/go-env.sh
[ -f go.mod ] || { echo "go.mod is missing."; exit 1; }
[ -d cmd/server ] || { echo "cmd/server (the program that serves the API) is missing."; exit 1; }
go build ./...
go build -o "${GOTMPDIR:-/tmp}/server" ./cmd/server
echo "Built cmd/server."
