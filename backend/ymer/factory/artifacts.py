"""Release artifacts in object storage (roadmap YM-05-04).

A release is a frozen copy of the app's files. Before this, the copy lived only in the
``factory_releases.files`` column. Now each release is also written to object storage
as one immutable JSON object, named by its digest, and the database keeps the metadata:
the object's key, its sha256, its size and a per-file manifest (path -> sha256).

``YMER_FACTORY_RELEASE_STORE`` picks the stage of the move (a dual-read migration):

- ``db``: as before, the database column only (also what tests use by default);
- ``dual`` (default): write both; read the database copy. A failed upload does not stop
  the release, it is logged and ``flask factory-artifacts backfill`` uploads it later;
- ``object``: write the object first and keep the column empty; read the object. If
  the upload or its read-back check fails, the release is not created, so a half
  written artifact can never be published.

Reads always go through ``release_files``: it returns the database copy when there is
one, else the object, after checking that the object's key belongs to this release's
workspace, factory and release (a row pointing at another tenant's object is refused)
and that its bytes hash to the recorded digest.

Retention: release objects are kept as long as their release. ``sweep`` deletes objects
no release points at any more (a deleted factory, or an upload whose release was rolled
back) once they are older than a grace period.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from ymer.models import FactoryRelease, Page

log = logging.getLogger(__name__)

PREFIX = "factory-releases/"
SCHEMA = "ymer.release-artifact/v1"
MODES = ("db", "dual", "object")


class ArtifactError(Exception):
    """An artifact could not be stored or read safely; the message is safe to show."""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def encode(files: dict[str, str]) -> bytes:
    return json.dumps({"schema": SCHEMA, "files": files}, sort_keys=True).encode()


def file_manifest(files: dict[str, str]) -> dict[str, str]:
    return {p: _sha(c.encode()) for p, c in sorted(files.items())}


def object_prefix(workspace_id: uuid.UUID, factory_id: uuid.UUID, release_id: uuid.UUID) -> str:
    return f"{PREFIX}{workspace_id}/{factory_id}/{release_id}/"


def _s3_and_bucket():
    from flask import current_app

    from ymer.app import settings_for
    from ymer.extensions import get_s3

    return get_s3(), settings_for(current_app).s3_bucket


def store(
    release: FactoryRelease,
    workspace_id: uuid.UUID,
    files: dict[str, str],
    *,
    s3=None,
    bucket: str | None = None,
) -> None:
    """Upload a release's files and record where they are. Raises ArtifactError when the
    object could not be written and read back intact."""
    if s3 is None:
        s3, bucket = _s3_and_bucket()
    if release.id is None:
        release.id = uuid.uuid4()
    data = encode(files)
    digest = _sha(data)
    key = f"{object_prefix(workspace_id, release.factory_id, release.id)}{digest}.json"
    try:
        s3.put_object(
            Bucket=bucket,
            Key=key,
            Body=data,
            ContentType="application/json",
            Metadata={"sha256": digest},
        )
        # Read it back: only an object whose bytes match is recorded.
        got = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    except Exception as exc:  # noqa: BLE001 - any client or network failure
        log.warning("Could not store release artifact %s", key, exc_info=True)
        raise ArtifactError("The release's files could not be saved to storage.") from exc
    if _sha(got) != digest:
        raise ArtifactError("The stored release files did not match what was written.")
    release.artifact_key = key
    release.artifact_digest = f"sha256:{digest}"
    release.artifact_size = len(data)
    release.file_manifest = file_manifest(files)


def _workspace_of(session: Session, release: FactoryRelease) -> uuid.UUID:
    page = session.get(Page, release.factory_id)
    if page is None:
        raise ArtifactError("This release's factory is gone.")
    return page.workspace_id


def check_key(release: FactoryRelease, workspace_id: uuid.UUID) -> None:
    """Refuse an artifact key that is not this release's own (another tenant's, say)."""
    key = release.artifact_key or ""
    digest = (release.artifact_digest or "").removeprefix("sha256:")
    expected = f"{object_prefix(workspace_id, release.factory_id, release.id)}{digest}.json"
    if not digest or key != expected:
        raise ArtifactError("This release's stored files belong to another release.")


def fetch(session: Session, release: FactoryRelease, *, s3=None, bucket: str | None = None) -> dict:
    check_key(release, _workspace_of(session, release))
    if s3 is None:
        s3, bucket = _s3_and_bucket()
    try:
        data = s3.get_object(Bucket=bucket, Key=release.artifact_key)["Body"].read()
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not read release artifact %s", release.artifact_key, exc_info=True)
        raise ArtifactError("This release's files could not be read from storage.") from exc
    if f"sha256:{_sha(data)}" != release.artifact_digest:
        raise ArtifactError("This release's stored files do not match their digest.")
    body = json.loads(data)
    if body.get("schema") != SCHEMA or not isinstance(body.get("files"), dict):
        raise ArtifactError("This release's stored files are in an unknown format.")
    return body["files"]


_CACHE = "_ymer_release_files"


def release_files(release: FactoryRelease, session: Session | None = None) -> dict[str, str]:
    """A release's files, from the database copy or else from object storage (verified)."""
    if release.files:
        return release.files
    cached = getattr(release, _CACHE, None)
    if cached is None:
        if release.artifact_key:
            session = session or object_session(release)
            if session is None:
                raise ArtifactError("This release's files cannot be read here.")
            cached = fetch(session, release)
        else:
            cached = {}
        setattr(release, _CACHE, cached)
    return cached


def save_new_release(
    session: Session, release: FactoryRelease, files: dict[str, str], mode: str
) -> None:
    """Put a new (not yet flushed) release's files where ``mode`` says."""
    if mode == "db":
        release.files = files
        return
    workspace_id = _workspace_of(session, release)
    if mode == "object":
        store(release, workspace_id, files)  # raises: the release is not created
        release.files = {}
        setattr(release, _CACHE, dict(files))
        return
    release.files = files
    try:
        store(release, workspace_id, files)
    except ArtifactError:
        log.warning("Release %s kept in the database only; backfill uploads it", release.id)


def backfill(session: Session, *, limit: int = 500) -> tuple[int, int]:
    """Upload the releases that have no artifact yet. Returns (stored, failed)."""
    stored = failed = 0
    rows = session.scalars(
        select(FactoryRelease).where(FactoryRelease.artifact_key.is_(None)).limit(limit)
    ).all()
    for release in rows:
        try:
            store(release, _workspace_of(session, release), release.files or {})
            stored += 1
        except ArtifactError:
            failed += 1
    session.flush()
    return stored, failed


def sweep(session: Session, *, older_than: timedelta, s3=None, bucket: str | None = None) -> int:
    """Delete release objects no release points at, older than ``older_than``."""
    if s3 is None:
        s3, bucket = _s3_and_bucket()
    known = set(
        session.scalars(
            select(FactoryRelease.artifact_key).where(FactoryRelease.artifact_key.is_not(None))
        )
    )
    cutoff = datetime.now(UTC) - older_than
    doomed, token = [], None
    while True:
        kwargs = {"Bucket": bucket, "Prefix": PREFIX}
        if token:
            kwargs["ContinuationToken"] = token
        page = s3.list_objects_v2(**kwargs)
        for obj in page.get("Contents", []):
            if obj["Key"] not in known and obj["LastModified"] < cutoff:
                doomed.append(obj["Key"])
        if not page.get("IsTruncated"):
            break
        token = page.get("NextContinuationToken")
    for start in range(0, len(doomed), 1000):
        batch = doomed[start : start + 1000]
        s3.delete_objects(
            Bucket=bucket, Delete={"Objects": [{"Key": k} for k in batch], "Quiet": True}
        )
    return len(doomed)
