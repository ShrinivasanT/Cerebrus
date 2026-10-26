"""Object storage for original files: a MinIO wrapper and an in-memory fake for tests."""

import asyncio
import io
from typing import Protocol
from urllib.parse import quote
from uuid import UUID

from minio import Minio
from minio.deleteobjects import DeleteObject


class ObjectStore(Protocol):
    async def put(self, key: str, data: bytes, content_type: str) -> None: ...
    async def delete(self, key: str) -> None: ...
    async def delete_prefix(self, prefix: str) -> int: ...


def _safe_external_id(external_id: str) -> str:
    # Percent-encode everything unsafe, in particular "/" so ids cannot add path segments.
    encoded = quote(external_id, safe="")
    return encoded.replace(".", "%2E") if encoded in {".", ".."} else encoded


def object_key(source_id: UUID, external_id: str, sha256_hex: str) -> str:
    return f"{document_prefix(source_id, external_id)}{sha256_hex}"


def document_prefix(source_id: UUID, external_id: str) -> str:
    return f"sources/{source_id}/{_safe_external_id(external_id)}/"


class MinioStore:
    """Wraps the blocking `minio` client; every call runs in a worker thread."""

    def __init__(
        self,
        endpoint: str,
        access_key: str,
        secret_key: str,
        bucket: str,
        *,
        secure: bool = False,
    ) -> None:
        self._client = Minio(endpoint, access_key=access_key, secret_key=secret_key, secure=secure)
        self._bucket = bucket

    def _ensure_bucket(self) -> None:
        if not self._client.bucket_exists(self._bucket):
            self._client.make_bucket(self._bucket)

    def _put(self, key: str, data: bytes, content_type: str) -> None:
        self._ensure_bucket()
        self._client.put_object(
            self._bucket, key, io.BytesIO(data), length=len(data), content_type=content_type
        )

    def _delete_prefix(self, prefix: str) -> int:
        names = [
            obj.object_name
            for obj in self._client.list_objects(self._bucket, prefix=prefix, recursive=True)
            if obj.object_name is not None
        ]
        errors = list(self._client.remove_objects(self._bucket, [DeleteObject(n) for n in names]))
        return len(names) - len(errors)

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        await asyncio.to_thread(self._put, key, data, content_type)

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(self._client.remove_object, self._bucket, key)

    async def delete_prefix(self, prefix: str) -> int:
        return await asyncio.to_thread(self._delete_prefix, prefix)


class InMemoryStore:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.content_types: dict[str, str] = {}

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        self.objects[key] = data
        self.content_types[key] = content_type

    async def delete(self, key: str) -> None:
        self.objects.pop(key, None)
        self.content_types.pop(key, None)

    async def delete_prefix(self, prefix: str) -> int:
        doomed = [k for k in self.objects if k.startswith(prefix)]
        for k in doomed:
            await self.delete(k)
        return len(doomed)
