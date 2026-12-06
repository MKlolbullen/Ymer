#!/usr/bin/env bash
# Install the pinned Linux amd64 release binary; no remote install script.
set -euo pipefail
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
curl --proto '=https' --tlsv1.2 --fail --silent --show-error --location --retry 3 \
  https://github.com/anchore/syft/releases/download/v1.57.2/syft_1.57.2_linux_amd64.tar.gz \
  -o "$tmp/syft.tar.gz"
echo "ad92bd3ec1b94a3df01d4d0aec199afa9c42b72e86da436ff5f837914d32706b  $tmp/syft.tar.gz" | sha256sum --check
mkdir -p "$RUNNER_TEMP/syft-bin"
tar -xzf "$tmp/syft.tar.gz" -C "$RUNNER_TEMP/syft-bin" syft
"$RUNNER_TEMP/syft-bin/syft" version
