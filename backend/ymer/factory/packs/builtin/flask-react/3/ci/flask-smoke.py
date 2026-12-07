"""Written by Ymer Factory: start the Flask app and request a few pages."""

import os
import sys

sys.path.insert(0, os.getcwd())
from app import create_app  # noqa: E402

try:
    app = create_app()
except TypeError:
    app = create_app({"TESTING": True})
app.testing = True
client = app.test_client()
rules = sorted(r.rule for r in app.url_map.iter_rules() if r.endpoint != "static")
print(f"The app started with {len(rules)} route(s).")
failed = False
for path in ["/", *[r for r in rules if "<" not in r and r.startswith("/api")][:5]]:
    status = client.get(path).status_code
    print(f"GET {path} -> {status}")
    failed = failed or status >= 500
sys.exit(1 if failed else 0)
