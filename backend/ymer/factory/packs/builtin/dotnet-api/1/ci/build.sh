#!/bin/sh
# Written by Ymer Factory. The same script runs in Ymer and in your CI.
set -eu
[ -f App.slnx ] || { echo "App.slnx is missing."; exit 1; }
dotnet build App.slnx -c Release -warnaserror -nologo -v quiet
