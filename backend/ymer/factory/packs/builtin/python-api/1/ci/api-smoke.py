"""Written by Ymer Factory: start the API, request its schema and a few routes."""

import os
import sys

sys.path.insert(0, os.getcwd())
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

failed = False
with TestClient(app) as client:
    schema = client.get("/openapi.json")
    print(f"GET /openapi.json -> {schema.status_code}")
    failed = schema.status_code != 200
    paths = schema.json().get("paths", {}) if schema.status_code == 200 else {}
    print(f"The API started with {len(paths)} path(s).")
    for path, methods in list(paths.items())[:5]:
        if "{" in path or "get" not in methods:
            continue
        status = client.get(path).status_code
        print(f"GET {path} -> {status}")
        failed = failed or status >= 500
sys.exit(1 if failed else 0)
