---
id: csv-dedupe
stack: rust-cli
---
# CSV de-duplicator

A Rust tool that removes duplicate rows from big CSV exports of our customer list, as one program people can download for Windows, macOS or Linux.

## Features

- Read a CSV file with a header row
- Treat rows as duplicates when chosen columns match, ignoring case and spaces
- Keep the first row of each group and write the rest to a separate file
- Report how many rows were kept and removed

## Out of scope

- Merging the fields of duplicate rows
