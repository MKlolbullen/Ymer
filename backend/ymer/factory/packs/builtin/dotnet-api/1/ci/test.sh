#!/bin/sh
# Written by Ymer Factory. The same script runs in Ymer and in your CI.
set -eu
dotnet test App.slnx -nologo
