---
id: license-check
stack: node-cli
---
# License check

A command-line tool for JavaScript developers that reports the licenses of the npm packages a project depends on.

## Features

- Read package.json files from a node_modules folder
- List each package with its name, version and license
- Fail with a clear message when a package uses a license on a deny list
- Print the report as a table or as JSON

## Out of scope

- Fetching license texts from the registry
