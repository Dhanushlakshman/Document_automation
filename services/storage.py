"""File storage for generated documents and uploads (local disk; point STORAGE_DIR at a persistent
disk on Render / Fly.io). Every lookup is tenant-filtered."""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from db.models import FileObject

ROOT = Path(__file__).resolve().parent.parent


def storage_dir() -> Path:
    return Path(os.environ.get("STORAGE_DIR") or (ROOT / "data" / "files"))


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._") or "file"


def put(session: Session, tenant_id: int, kind: str, filename: str, data: bytes) -> FileObject:
    sha = hashlib.sha256(data).hexdigest()
    key = f"{tenant_id}/{sha[:2]}/{sha[:16]}_{_safe(filename)}"
    path = storage_dir() / key
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_bytes(data)
    row = FileObject(tenant_id=tenant_id, storage_key=key, filename=filename, sha256=sha, kind=kind)
    session.add(row)
    session.flush()
    return row


def read(session: Session, tenant_id: int, file_id: int) -> bytes:
    row = session.scalar(select(FileObject).where(FileObject.tenant_id == tenant_id, FileObject.id == file_id))
    if row is None:
        raise FileNotFoundError("File not found for this tenant")
    path = (storage_dir() / row.storage_key).resolve()
    if storage_dir().resolve() not in path.parents:
        raise FileNotFoundError("Invalid storage key")
    return path.read_bytes()
