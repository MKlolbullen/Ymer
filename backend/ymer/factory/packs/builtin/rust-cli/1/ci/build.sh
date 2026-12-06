#!/bin/sh
# Written by Ymer Factory. The same script runs in Ymer and in your CI.
set -eu
[ -f Cargo.toml ] || { echo "Cargo.toml is missing."; exit 1; }
[ -f src/main.rs ] || { echo "src/main.rs (the program) is missing."; exit 1; }
cargo build --all-targets -q
echo "Built."
