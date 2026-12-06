#!/bin/sh
# Written by Ymer Factory. The same script runs in Ymer and in your CI.
set -eu
cargo fmt --check
cargo clippy --all-targets -q -- -D warnings
echo "cargo fmt and clippy OK."
