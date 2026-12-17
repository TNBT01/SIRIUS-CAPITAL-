import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

from app.core.errors import StorageIntegrityError


@dataclass(frozen=True)
class ObjectRef:
    sha256: str
    path: str
    size: int


class LocalObjectStore:
    def __init__(self, root: Path):
        self.root = Path(root)

    def put_bytes(self, body: bytes) -> ObjectRef:
        digest = hashlib.sha256(body).hexdigest()
        target = self.root / digest[:2] / digest
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            with target.open("xb") as output:
                output.write(body)
                output.flush()
                os.fsync(output.fileno())
        except FileExistsError:
            if target.read_bytes() != body:
                raise StorageIntegrityError("Existing content-addressed object failed its byte check")
        return ObjectRef(digest, str(target), len(body))

    def read_bytes(self, digest: str) -> bytes:
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError("invalid SHA-256 object key")
        path = self.root / digest[:2] / digest
        body = path.read_bytes()
        if hashlib.sha256(body).hexdigest() != digest:
            raise StorageIntegrityError("Stored object failed its SHA-256 check")
        return body
