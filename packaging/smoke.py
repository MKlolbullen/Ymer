#!/usr/bin/env python3
"""Smoke-test a running Ymer server bundle through its public port.

Uses self-registration or provisions two private workspace owners, then creates
a document, uploads a file and downloads it
through the presigned link (which goes through the bundled nginx to MinIO).

    python3 packaging/smoke.py [http://localhost:8080]
    python3 packaging/smoke.py --private-bundle /path/to/extracted/bundle
    python3 packaging/smoke.py --save-state state.json        # remember what it made
    python3 packaging/smoke.py --expect-restored state.json   # after ymerctl restore
"""

import argparse
import json
import os
import secrets
import subprocess
from concurrent.futures import ThreadPoolExecutor
import urllib.error
import urllib.request
import uuid
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("url", nargs="?", default="http://localhost:8080")
parser.add_argument(
    "--private-bundle", type=Path, help="Directory containing the running bundle's ymerctl"
)
parser.add_argument("--save-state", type=Path, help="Write the disposable account and restoration state")
parser.add_argument(
    "--collab", action="store_true", help="Run the real WebSocket smoke test (collab npm ci required)"
)
parser.add_argument(
    "--expect-restored",
    type=Path,
    help="Only check that the account and file from an earlier --save-state run are back",
)
args = parser.parse_args()
base = args.url.rstrip("/")
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(method, path, body=None, token=None, raw=None, ctype="application/json"):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(base + "/api" + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", ctype)
    if token:
        req.add_header("Authorization", "Bearer " + token)
    with opener.open(req, timeout=30) as resp:
        return None if resp.status == 204 else json.load(resp)


def new_account(name):
    return {
        "email": f"smoke-{uuid.uuid4().hex}@example.com",
        "display_name": name,
        "password": secrets.token_urlsafe(32),
    }


def provision(bundle, account):
    password = account["password"]
    subprocess.run(
        [
            str(bundle.resolve() / "ymerctl"),
            "compose",
            "exec",
            "-T",
            "api",
            "flask",
            "--app",
            "wsgi",
            "create-user",
            "--email",
            account["email"],
            "--display-name",
            account["display_name"],
        ],
        input=f"{password}\n{password}\n",
        text=True,
        check=True,
        timeout=60,
        stdout=subprocess.DEVNULL,
    )
    return call(
        "POST",
        "/auth/login",
        {
            "email": account["email"],
            "password": password,
            "session": "token",
        },
    )["access_token"]


def private_workspace(bundle):
    assert call("GET", "/auth/registration")["enabled"] is False, "registration is open"
    try:
        call("POST", "/auth/register", {**new_account("Third user"), "session": "token"})
    except urllib.error.HTTPError as exc:
        if exc.code != 403:
            raise
    else:
        raise AssertionError("public registration created a third account")

    first, second = new_account("First owner"), new_account("Second owner")
    first_token = provision(bundle, first)
    second_token = provision(bundle, second)
    workspace = call("POST", "/workspaces", {"name": "Private smoke"}, first_token)["workspace"][
        "id"
    ]
    path = f"/workspaces/{workspace}"
    call("POST", path + "/members", {"email": second["email"], "role": "owner"}, first_token)
    for owner, token in ((first, first_token), (second, second_token)):
        name = f"Renamed by {owner['display_name']}"
        updated = call("PATCH", path, {"name": name}, token)["workspace"]
        assert (updated["role"], updated["name"]) == ("owner", name)
    return workspace, first_token, second_token


def expect_status(code, method, path, body=None, token=None):
    try:
        call(method, path, body, token)
    except urllib.error.HTTPError as exc:
        assert exc.code == code, f"expected HTTP {code}, got {exc.code}: {method} {path.split('/public/')[0]}"
    else:
        raise AssertionError(f"expected HTTP {code}: {method}")


def status_of(method, path):
    """The HTTP status of a request outside /api, through the bundled nginx."""
    req = urllib.request.Request(base + path, method=method, data=b"" if method == "POST" else None)
    try:
        with opener.open(req, timeout=30) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code


def verify_private_paths():
    # Metrics and the backend's notification endpoint are for the Docker network only.
    # nginx's /collab location strips "/collab" and an optional slash, so every spelling
    # it would turn into /metrics or /internal/... must be refused before that.
    room = "/internal/database-changed/00000000-0000-0000-0000-000000000000"
    refused = [("GET", "/metrics")]
    refused += [("GET", prefix + "metrics") for prefix in ("/collab/", "/collab", "/collab//")]
    refused += [("POST", prefix + room[1:]) for prefix in ("/collab/", "/collab", "/collab//")]
    for method, path in refused:
        status = status_of(method, path)
        assert status == 404, f"{method} {path} is reachable from outside: HTTP {status}"
    assert status_of("GET", "/collab/health") == 200, "the collab service is not reachable through /collab"


def verify_navigation(state, token):
    root = f"/workspaces/{state['workspace']}"
    data = call("GET", root + "/dashboard", token=token)
    assert state["page"] in [entry["page"]["id"] for entry in data["favourites"]]
    assert state["page"] in [entry["page"]["id"] for entry in data["recents"]]
    row = call("GET", state["row_path"], token=token)["row"]
    assert row["values"][state["title_prop"]] == "Owner A"
    assert row["values"][state["detail_prop"]] == "Owner B"
    notes = call("GET", state["row_path"] + "/body", token=token)["page"]
    assert notes["id"] == state["notes"]
    assert call("GET", "/public/" + state["public_token"])["title"] == "Doc"


def exercise_workspace(workspace, page_id, first_token, second_token=None):
    root = f"/workspaces/{workspace}"
    page_path = root + "/pages/" + page_id
    dashboard = root + "/dashboard"
    other = second_token or first_token
    call("PUT", dashboard + f"/pages/{page_id}/favourite", {"favourite": True}, first_token)
    call("POST", dashboard + f"/pages/{page_id}/opened", token=first_token)
    if second_token:
        personal = call("GET", dashboard, token=second_token)
        assert not personal["favourites"] and not personal["recents"], "private navigation leaked"
        call("POST", root + "/presence", token=first_token)
        active = call("POST", root + "/presence", token=second_token)["members"]
        assert len(active) == 2, "both owners must be present"
    db = call("POST", root + "/pages", {"type": "database", "title": "Shared work"}, first_token)["page"]
    db_path = root + "/databases/" + db["id"]
    title = next(p["id"] for p in call("GET", db_path, token=first_token)["properties"] if p["type"] == "title")
    detail = call("POST", db_path + "/properties", {"type": "text", "name": "Details"}, other)["property"]["id"]
    row = call("POST", db_path + "/rows", {"values": {}}, first_token)["row"]
    row_path = db_path + "/rows/" + row["id"]
    # Independent connections: either patch may commit first, both fields must survive.
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(call, "PATCH", row_path, {"values": {title: "Owner A"}}, first_token)
        b = pool.submit(call, "PATCH", row_path, {"values": {detail: "Owner B"}}, other)
        a.result()
        b.result()
    notes = call("POST", row_path + "/body", token=first_token)["page"]
    assert call("POST", row_path + "/body", token=other)["page"]["id"] == notes["id"]
    first = call("POST", page_path + "/public-share", token=first_token)["share"]
    assert call("GET", "/public/" + first["token"])["title"] == "Doc"
    call("DELETE", page_path + "/public-share", token=other)
    expect_status(404, "GET", "/public/" + first["token"])
    second = call("POST", page_path + "/public-share", token=other)["share"]
    assert first["token"] != second["token"]
    state = {
        "workspace": workspace, "page": page_id, "row_path": row_path,
        "title_prop": title, "detail_prop": detail, "notes": notes["id"],
        "public_token": second["token"],
    }
    verify_navigation(state, first_token)
    if second_token:
        assert call("GET", row_path, token=second_token)["row"]["values"][title] == "Owner A"
        if args.collab:
            # Credentials are transient and passed on stdin, not via argv or a saved artifact.
            subprocess.run(
                ["node", str(Path(__file__).resolve().parents[1] / "collab" / "smoke.ts")],
                input=json.dumps({"url": base, "first": first_token, "second": second_token, **state}),
                text=True, timeout=100, check=True,
            )
    status = call("GET", "/ai/status", token=first_token)
    if status["demo"] and status["semantic_search"]:
        result = call("POST", root + "/ai/ask", {
            "question": "Describe the document", "context_page_ids": [page_id], "provider": "server",
        }, first_token)
        assert result["demo"]
        conversation = root + "/ai/conversations/" + result["conversation"]["id"]
        call("PATCH", conversation, {"title": "Smoke conversation"}, first_token)
        if second_token:
            expect_status(404, "GET", conversation, token=second_token)
        assert call("GET", conversation, token=first_token)["conversation"]["title"] == "Smoke conversation"
    print("smoke: workspace data, navigation, row notes and snapshot lifecycle passed")
    return state


ready = call("GET", "/health/ready")
assert ready["status"] == "ok", ready
verify_private_paths()

if args.expect_restored:
    state = json.loads(args.expect_restored.read_text())
    token = call(
        "POST",
        "/auth/login",
        {"email": state["email"], "password": state["password"], "session": "token"},
    )["access_token"]
    file = call("GET", state["file_path"], token=token)["file"]
    with opener.open(file["url"], timeout=30) as resp:
        assert resp.read() == b"hello from the smoke test\n", "the restored file differs"
    if "workspace" in state:
        verify_navigation(state, token)
    print(f"smoke: ok ({base}, account, file and workspace state restored from the backup)")
    raise SystemExit(0)

account = None
second_token = None
if args.private_bundle:
    workspace, token, second_token = private_workspace(args.private_bundle)
else:
    account = new_account("Smoke")
    token = call("POST", "/auth/register", {**account, "session": "token"})["access_token"]
    workspace = call("POST", "/workspaces", {"name": "Smoke"}, token)["workspace"]["id"]
page = call("POST", f"/workspaces/{workspace}/pages", {"title": "Doc", "type": "document"}, token)
page_id = (page.get("page") or page)["id"]
boundary = uuid.uuid4().hex
payload = (
    f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="hello.txt"\r\n'
    f"Content-Type: text/plain\r\n\r\nhello from the smoke test\n\r\n--{boundary}--\r\n"
).encode()
uploaded = call(
    "POST",
    f"/workspaces/{workspace}/pages/{page_id}/files",
    token=token,
    raw=payload,
    ctype=f"multipart/form-data; boundary={boundary}",
)
with opener.open(uploaded["file"]["url"], timeout=30) as resp:
    assert resp.read() == b"hello from the smoke test\n"
state = exercise_workspace(workspace, page_id, token, second_token)
if args.save_state:
    assert account, "--save-state needs open registration"
    file_path = f"/workspaces/{workspace}/pages/{page_id}/files/{uploaded['file']['id']}"
    # This file contains disposable credentials; never upload it as CI evidence.
    fd = os.open(args.save_state, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as out:
        json.dump({**account, **state, "file_path": file_path}, out)
with opener.open(base + "/w/anything", timeout=30) as resp:
    assert b'id="root"' in resp.read(), "the app shell is not served for client routes"
print(f"smoke: ok ({base}, {'private' if args.private_bundle else 'open'} registration)")
