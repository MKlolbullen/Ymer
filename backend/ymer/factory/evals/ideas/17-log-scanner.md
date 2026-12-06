---
id: log-scanner
stack: rust-cli
---
# Log scanner

A fast command-line tool written in Rust that scans large server log files and summarises the errors in them.

## Features

- Read one or more log files, or standard input
- Count lines by level: error, warning and info
- Show the ten most common error messages with their counts
- Print the summary as text or as JSON

## Out of scope

- Following a log file as it grows
