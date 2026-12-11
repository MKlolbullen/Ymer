# ruff: noqa: F811  (pytest fixtures shared from test_databases are arguments here)
"""The NUL character (U+0000). PostgreSQL cannot store it in text or JSON, so text is
taken without it wherever it comes in: API bodies, imports and the text read out of a
live page. Before, each of these was a 500, and a live page holding one could never be
saved again. Binary content (a page's Yjs state, uploaded files) is kept as it is."""

import io
import zipfile

import pycrdt
import pytest
from sqlalchemy import select

from tests.conftest import TEST_COLLAB_SECRET
from tests.fakes import FakeS3
from tests.test_databases import db_url, schema, team, title_id  # noqa: F401
from ymer.content import outline, summarize
from ymer.models import AuditEvent, DatabaseRow, DocumentContent, Page, PageType
from ymer.text import storable

pytestmark = pytest.mark.db

NUL = "a\u0000b"


def test_storable_walks_json_and_leaves_everything_else():
    given = {"k\x00": ["x\x00y", {"deep": "\x00"}, 3, None, True, 1.5], "plain": "text"}
    assert storable(given) == {"k": ["xy", {"deep": ""}, 3, None, True, 1.5], "plain": "text"}
    assert storable("no change") == "no change"
    assert storable(b"\x00bytes") == b"\x00bytes"


def test_api_bodies_are_stored_without_it(client, team, db):
    h = team.owner.headers
    resp = client.post(f"{team.base}/pages", json={"type": "document", "title": NUL}, headers=h)
    assert resp.status_code == 201 and resp.get_json()["page"]["title"] == "ab"
    doc = resp.get_json()["page"]["id"]
    resp = client.post(f"{team.base}/pages/{doc}/comments", json={"body": NUL}, headers=h)
    assert resp.status_code == 201 and resp.get_json()["comment"]["body"] == "ab"
    resp = client.post("/api/workspaces", json={"name": NUL}, headers=h)
    assert resp.status_code == 201 and resp.get_json()["workspace"]["name"] == "ab"

    # Free-form JSON too: row values, option names, a view's filter value.
    tid = title_id(client, team, team.tasks)
    resp = client.post(
        db_url(team, team.tasks, "/properties"),
        json={"name": f"Sta{NUL}tus", "type": "select", "config": {"options": [{"name": NUL}]}},
        headers=h,
    )
    assert resp.status_code == 201, resp.get_json()
    status = resp.get_json()["property"]
    assert status["name"] == "Staabtus" and status["config"]["options"][0]["name"] == "ab"
    resp = client.post(db_url(team, team.tasks, "/rows"), json={"values": {tid: NUL}}, headers=h)
    assert resp.status_code == 201 and resp.get_json()["row"]["values"][tid] == "ab"
    resp = client.post(
        db_url(team, team.tasks, "/views"),
        json={
            "name": "V",
            "type": "table",
            "config": {"filters": [{"property_id": tid, "op": "equals", "value": NUL}]},
        },
        headers=h,
    )
    assert resp.status_code == 201, resp.get_json()
    assert resp.get_json()["view"]["config"]["filters"][0]["value"] == "ab"


def test_signing_in_and_up_with_it(client, db):
    # Unauthenticated, and it used to fail in the query that looks the account up.
    resp = client.post("/api/auth/login", json={"email": "a\u0000@example.com", "password": "x"})
    assert resp.status_code == 401
    secret = "correct horse\u0000battery"
    resp = client.post(
        "/api/auth/register",
        json={"email": "nul@example.com", "password": secret, "display_name": NUL},
    )
    assert resp.status_code == 201 and resp.get_json()["user"]["display_name"] == "ab"
    # A password is hashed, never stored, so it stays exactly as typed.
    sign_in = {"email": "nul@example.com", "password": secret}
    assert client.post("/api/auth/login", json=sign_in).status_code == 200
    sign_in["password"] = secret.replace("\x00", "")
    assert client.post("/api/auth/login", json=sign_in).status_code == 401


@pytest.mark.parametrize(
    "path",
    [
        "/search?q=a%00b",
        "/search?q=a\x00b",  # as it is, which a server in front would not pass on
        "/ai/search?q=a%00b",
        "/databases/{tasks}/rows?q=a%00b",
        "/audit?action=a%00b",
        "/pages?parent_id=%00",
    ],
)
def test_an_address_with_it_is_a_bad_request(client, team, path):
    resp = client.get(team.base + path.format(tasks=team.tasks), headers=team.owner.headers)
    assert resp.status_code == 400, resp.get_json()


def state_of(text: str) -> bytes:
    doc = pycrdt.Doc()
    paragraph = doc.get("default", type=pycrdt.XmlFragment).children.append(
        pycrdt.XmlElement("paragraph")
    )
    paragraph.children.append(pycrdt.XmlText(text))
    return doc.get_update()


def test_a_live_page_holding_it_still_saves(client, team, db):
    resp = client.post(
        f"{team.base}/pages", json={"type": "document", "title": "Doc"}, headers=team.owner.headers
    )
    doc = resp.get_json()["page"]["id"]
    headers = {"X-Ymer-Collab-Secret": TEST_COLLAB_SECRET}
    url = f"/internal/collab/documents/{doc}"
    state = state_of("pasted\u0000text")
    assert b"\x00" in state
    assert client.put(url, data=state, headers=headers).status_code == 204
    assert db.get(DocumentContent, doc).state == state  # the page itself is untouched
    assert db.get(Page, doc).content_text == "pasted text"
    assert client.get(url, headers=headers).data == state
    # ...and so does every save after it.
    assert client.put(url, data=state_of("more\u0000 words"), headers=headers).status_code == 204
    db.expire_all()
    assert db.get(Page, doc).content_text == "more words"


def test_text_read_from_any_live_page_has_none():
    assert summarize(state_of("one\x00two")).text == "one two"
    assert outline(state_of("one\x00two"), PageType.DOCUMENT) == "one two"

    mindmap = pycrdt.Doc()
    nodes = mindmap.get("mindmap", type=pycrdt.Map)
    nodes["root"] = pycrdt.Map({"label": "Ro\x00ot", "parent": None, "y": 0})
    state = mindmap.get_update()
    assert "\x00" not in summarize(state, PageType.MINDMAP).text
    assert "\x00" not in outline(state, PageType.MINDMAP)

    drawing = pycrdt.Doc()
    elements = drawing.get("drawing", type=pycrdt.Map)
    elements["t"] = {"type": "text", "text": "la\x00bel", "x": 0, "y": 0}
    state = drawing.get_update()
    assert "\x00" not in summarize(state, PageType.DRAWING).text
    assert "\x00" not in outline(state, PageType.DRAWING)


def zipped(files: dict[str, bytes | str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def test_imports_are_stored_without_it(app, client, team, db):
    app.extensions["s3"] = app.extensions["s3_public"] = FakeS3()

    def upload(files: dict[str, bytes | str]):
        resp = client.post(
            f"{team.base}/import",
            data={
                "file": [
                    (io.BytesIO(c if isinstance(c, bytes) else c.encode()), n)
                    for n, c in files.items()
                ]
            },
            content_type="multipart/form-data",
            headers=team.owner.headers,
        )
        assert resp.status_code == 201, resp.get_json()
        return resp.get_json()["pages"]

    def cells(database_id) -> list[list[str]]:
        names = {p["id"]: p["name"] for p in schema(client, team, database_id)["properties"]}
        found = db.scalars(select(DatabaseRow).where(DatabaseRow.database_id == database_id))
        return [sorted(f"{names[k]}={v}" for k, v in row.values.items()) for row in found]

    (table,) = upload({"Ta\x00ble.csv": "Name,No\x00te\nx,a\x00b\n"})
    assert table["title"] == "Table"
    assert cells(table["id"]) == [["Name=x", "Note=ab"]]

    (records,) = upload({"Records.json": '[{"name": "a\\u0000b", "no\\u0000te": "c\\u0000"}]'})
    assert cells(records["id"]) == [["name=ab", "note=c"]]

    (note,) = upload({"Note.md": "# Ti\x00tle\n\nbody \x00 text\n"})
    assert note["title"] == "Title"
    assert "\x00" not in db.get(Page, note["id"]).content_text

    (folder,) = upload(
        {"Export.zip": zipped({"Folder/Page.md": "he\x00llo", "Folder/T.csv": "a,b\n\x001,2\n"})}
    )
    assert folder["title"] == "Folder"


def test_an_address_path_with_it_is_a_bad_request(client, db):
    assert client.get("/api/portal/a%00b").status_code == 400
    assert client.get("/api/billing/fake/checkout/a%00b").status_code == 400


# --- lone surrogates ---------------------------------------------------------------------
# JSON can spell half of a surrogate pair ("\ud800"); Python reads it as a character that
# cannot be encoded, so PostgreSQL can store it no more than NUL. It is dropped the same way.


def post_raw(client, url, body: str, headers):
    return client.post(url, data=body.encode(), content_type="application/json", headers=headers)


def test_half_a_surrogate_pair_is_dropped_like_nul(client, team):
    h = team.owner.headers
    assert storable({"k\ud800": ["x\udfffy", "ok \U0001f600"]}) == {"k": ["xy", "ok \U0001f600"]}
    tid = title_id(client, team, team.tasks)
    # Free-form JSON is not checked by the body's model, so these reached the database.
    resp = post_raw(
        client, db_url(team, team.tasks, "/rows"), f'{{"values": {{"{tid}": "a\\ud800b"}}}}', h
    )
    assert resp.status_code == 201, resp.get_json()
    assert resp.get_json()["row"]["values"][tid] == "ab"
    resp = post_raw(
        client,
        db_url(team, team.tasks, "/views"),
        '{"name": "V", "type": "table", "config": {"filters": '
        f'[{{"property_id": "{tid}", "op": "equals", "value": "a\\udc00b"}}]}}}}',
        h,
    )
    assert resp.status_code == 201, resp.get_json()
    assert resp.get_json()["view"]["config"]["filters"][0]["value"] == "ab"
    # A whole pair is one ordinary character and stays.
    resp = post_raw(
        client, f"{team.base}/pages", '{"type": "document", "title": "a\\ud83d\\ude00b"}', h
    )
    assert resp.status_code == 201 and resp.get_json()["page"]["title"] == "a\U0001f600b"
    resp = post_raw(client, f"{team.base}/pages", '{"type": "document", "title": "a\\ud83db"}', h)
    assert resp.status_code == 201 and resp.get_json()["page"]["title"] == "ab"


def test_imported_json_with_half_a_surrogate_pair(app, client, team, db):
    app.extensions["s3"] = app.extensions["s3_public"] = FakeS3()
    resp = client.post(
        f"{team.base}/import",
        data={"file": (io.BytesIO(b'[{"name": "a\\ud800b", "note": "c"}]'), "Records.json")},
        content_type="multipart/form-data",
        headers=team.owner.headers,
    )
    assert resp.status_code == 201, resp.get_json()
    (row,) = db.scalars(
        select(DatabaseRow).where(DatabaseRow.database_id == resp.get_json()["pages"][0]["id"])
    )
    assert sorted(row.values.values()) == ["ab", "c"]


def test_a_user_agent_with_nul_is_recorded_without_it(client, db):
    # Sign-in failures are written to the audit log with the browser's User-Agent.
    resp = client.post(
        "/api/auth/login",
        json={"email": "nobody@example.com", "password": "x"},
        headers={"User-Agent": "a\x00b"},
    )
    assert resp.status_code == 401
    assert db.scalars(select(AuditEvent.user_agent)).all() == ["ab"]


# --- deeply nested JSON ------------------------------------------------------------------


def test_deeply_nested_json_is_cleaned_without_recursion():
    # The JSON parser reads deeper than Python will recurse, so the walk is a loop.
    deep: list = ["x\x00"]
    for _ in range(50_000):
        deep = [deep, {"k\x00": "v"}]
    cleaned = storable(deep)
    for _ in range(50_000):
        assert cleaned[1] == {"k": "v"}
        cleaned = cleaned[0]
    assert cleaned == ["x"]
    # Order is kept, and of two keys that clean to the same one the later wins, as when
    # a JSON object repeats a key.
    assert list(storable({"b": 1, "a\x00": 2, "a": 3, "c": [1, "2\x00"]}).items()) == [
        ("b", 1),
        ("a", 3),
        ("c", [1, "2"]),
    ]


@pytest.mark.parametrize("depth", [1_500, 100_000])
def test_a_deeply_nested_body_is_not_a_server_error(client, team, depth):
    # 1 500 levels parse but used to overflow the walk that cleans the text; 100 000 do
    # not even parse (RecursionError, which is not the ValueError Flask expects).
    body = '{"type": "document", "title": "Deep", "extra": ' + "[" * depth + "]" * depth + "}"
    resp = post_raw(client, f"{team.base}/pages", body, team.owner.headers)
    assert resp.status_code in (201, 400), resp.get_json()
    assert (resp.status_code == 400) == (depth == 100_000)
    resp = post_raw(client, "/api/auth/login", body, {})
    assert resp.status_code in (400, 422)
