#!/bin/sh
# Written by Ymer Factory. The same script runs in Ymer and in your CI.
set -eu
dotnet format whitespace App.slnx --verify-no-changes
echo "Formatting OK."
