#!/bin/sh
# Written by Ymer Factory. The same script runs in Ymer and in your CI.
# Runs the program with --help and --version: both must work and print something.
set -eu
help=$(cargo run -q -- --help)
[ -n "$help" ] || { echo "--help printed nothing."; exit 1; }
echo "$help" | head -n 20
version=$(cargo run -q -- --version)
[ -n "$version" ] || { echo "--version printed nothing."; exit 1; }
echo "$version"
