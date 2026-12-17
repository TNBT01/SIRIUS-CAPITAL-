import hashlib

import pytest

from app.core.errors import StorageIntegrityError
from app.storage.object_store import LocalObjectStore


def test_content_addressed_store_is_write_once_and_deduplicates(tmp_path):
    store = LocalObjectStore(tmp_path)
    first = store.put_bytes(b"source-response")
    repeated = store.put_bytes(b"source-response")
    changed = store.put_bytes(b"changed-response")
    assert first == repeated
    assert first.sha256 == hashlib.sha256(b"source-response").hexdigest()
    assert first.sha256 != changed.sha256
    assert store.read_bytes(first.sha256) == b"source-response"


def test_store_detects_changed_object_bytes(tmp_path):
    store = LocalObjectStore(tmp_path)
    ref = store.put_bytes(b"immutable")
    from pathlib import Path
    Path(ref.path).write_bytes(b"tampered")
    with pytest.raises(StorageIntegrityError):
        store.read_bytes(ref.sha256)
