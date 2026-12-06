#!/bin/sh
# Written by Ymer Factory. The same script runs in Ymer and in your CI.
set -eu
cd backend && python ../.ymer-ci/flask-smoke.py
