#!/bin/sh
# Written by Ymer Factory. The same script runs in Ymer and in your CI.
set -eu
. .ymer-ci/go-env.sh
unformatted=$(gofmt -l $(find . -name '*.go' -not -path './.ymer-tmp/*' -not -path './vendor/*'))
if [ -n "$unformatted" ]; then
  echo "These files need gofmt -w:"
  echo "$unformatted"
  exit 1
fi
go vet ./...
echo "gofmt and go vet OK."
