---
id: uptime-pings
stack: go-api
---
# Uptime pings

A small Go service that our servers ping every minute, so we can see which ones went quiet. Our platform team runs everything as Go binaries.

## Features

- Record a ping: server name and the time it was sent
- List servers with the time of their last ping
- Flag a server as down when it has not pinged for five minutes
- Show the downtime of one server over the last day

## Out of scope

- Sending alerts by email or chat
