---
id: webhook-inbox
stack: python-api
---
# Webhook inbox

A JSON API that receives webhooks from a payment provider, stores each event and lets our other services read them.

## Features

- Receive events: type, payload and a signature header, rejecting a bad signature
- List events by type, newest first
- Mark an event handled
- Ignore an event it has already stored

## Out of scope

- Forwarding events to other services
