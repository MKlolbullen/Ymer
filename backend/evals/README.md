# Factory eval baselines

Stored reports of `flask --app wsgi factory-eval` (see "Factory eval" in DEVELOPMENT.md).

- `baselines/fake.json`: the fake model and sandbox. Deterministic; PR CI compares every
  run with it and fails on a regression.
- `baselines/real.json` (add it): a run with a real model and the Docker sandbox. The
  manual "Factory eval" workflow compares with it when it exists.
