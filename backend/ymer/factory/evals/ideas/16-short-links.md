---
id: short-links
stack: go-api
---
# Short links

A link shortener API written in Go for our marketing team's campaigns.

## Features

- Create a short code for a long URL, rejecting URLs that are not http or https
- Redirect a short code to its URL and count the visit
- List links with their visit counts, most visited first
- Let a link expire on a given date

## Out of scope

- Custom domains
