---
id: changelog
stack: node-cli
---
# Changelog writer

A command-line tool for our JavaScript team, run with Node.js, that turns commit messages into a changelog.

## Features

- Read conventional commit messages from a text file, one per line
- Group them by type: features, fixes and other changes
- Write a CHANGELOG.md section for a given version and date
- Leave out commits marked as chores

## Out of scope

- Reading commits straight from git
