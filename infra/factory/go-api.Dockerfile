# Sandbox image for the "go-api" stack: Go and its standard library, no modules (builds
# run without network, so apps use the standard library only).
# The sandbox's /tmp cannot run programs and the root file system is read-only, so
# /opt/ymer/go-env.sh points Go's temporary files at the app folder and copies a warm
# build cache (the standard library compiled once here) to /tmp, which makes the first
# `go test` in each container seconds instead of most of a minute. The entrypoint runs it
# for every command; /opt/ymer/run-tests.sh and the check scripts source it too.
FROM golang:1.27.4-bookworm@sha256:ce59b41415e2524ae99926fe1f37ce48ba8c194dcbd2a56a65436cdcefa2bd34
ENV GOTOOLCHAIN=local \
    GOPROXY=off \
    GOFLAGS=-buildvcs=false \
    GOTELEMETRY=off \
    CGO_ENABLED=0
RUN printf '%s\n' \
      '# Sourced: prepare Go for the Ymer sandbox (no network, /tmp cannot run programs).' \
      'if [ -z "${GOCACHE:-}" ]; then' \
      '  export GOCACHE=/tmp/ymer-gocache' \
      '  [ -d "$GOCACHE" ] || cp -R /opt/ymer/gocache "$GOCACHE" 2>/dev/null || true' \
      'fi' \
      'if [ -z "${GOTMPDIR:-}" ] && mkdir -p .ymer-tmp 2>/dev/null; then' \
      '  export GOTMPDIR="$PWD/.ymer-tmp"' \
      'fi' > /opt/go-env.sh \
 && mkdir -p /opt/ymer && mv /opt/go-env.sh /opt/ymer/go-env.sh \
 && printf '%s\n' '#!/bin/sh' '. /opt/ymer/go-env.sh' 'exec "$@"' > /opt/ymer/entrypoint.sh \
 && printf '%s\n' '#!/bin/sh' 'set -eu' '. /opt/ymer/go-env.sh' 'exec go test ./...' \
      > /opt/ymer/run-tests.sh \
 && chmod 755 /opt/ymer/*.sh \
 && mkdir -p /tmp/warm/internal/web \
 && cd /tmp/warm \
 && printf 'module warm\n\ngo 1.27\n' > go.mod \
 && printf '%s\n' 'package web' \
      'import (' '"database/sql"' '"encoding/json"' '"errors"' '"fmt"' '"log/slog"' \
      '"net/http"' '"os"' '"slices"' '"sort"' '"strconv"' '"strings"' '"sync"' '"time"' ')' \
      'var _ = []any{sql.ErrNoRows, json.Marshal, errors.New, fmt.Sprint, slog.Info,' \
      'http.NewServeMux, os.Getenv, slices.Sort[[]int], sort.Ints, strconv.Itoa,' \
      'strings.TrimSpace, &sync.Mutex{}, time.Now}' > internal/web/web.go \
 && printf '%s\n' 'package web' 'import ("net/http/httptest"; "testing")' \
      'func TestWarm(t *testing.T) { _ = httptest.NewRecorder() }' > internal/web/web_test.go \
 && GOCACHE=/opt/ymer/gocache go vet ./... \
 && GOCACHE=/opt/ymer/gocache go test ./... \
 && GOCACHE=/opt/ymer/gocache go build ./... \
 && cd / && rm -rf /tmp/warm && chmod -R a+rX /opt/ymer
ENTRYPOINT ["/opt/ymer/entrypoint.sh"]
WORKDIR /work
