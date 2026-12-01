from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path
from typing import Protocol


class ObjectStorage(Protocol):
    backend: str

    def put_file(self, source: Path, key: str, content_type: str | None = None) -> str: ...
    def materialize_uri(self, uri: str) -> Path: ...
    def materialize_key(self, key: str) -> Path: ...
    def delete_uri(self, uri: str) -> None: ...


class LocalObjectStorage:
    backend = "local"

    def __init__(self, root: Path):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        path = (self.root / key.lstrip("/")).resolve()
        if self.root not in path.parents and path != self.root:
            raise ValueError("对象键越过存储根目录")
        return path

    def put_file(self, source: Path, key: str, content_type: str | None = None) -> str:
        destination = self._path(key)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if source.resolve() != destination:
            shutil.copy2(source, destination)
        return str(destination)

    def materialize_uri(self, uri: str) -> Path:
        path = Path(uri).resolve()
        if not path.is_file():
            raise FileNotFoundError(uri)
        return path

    def materialize_key(self, key: str) -> Path:
        path = self._path(key)
        if not path.is_file():
            raise FileNotFoundError(key)
        return path

    def delete_uri(self, uri: str) -> None:
        path = Path(uri).resolve()
        if self.root in path.parents:
            path.unlink(missing_ok=True)


class S3ObjectStorage:
    backend = "s3"

    def __init__(
        self,
        bucket: str,
        namespace: str,
        cache_root: Path,
        *,
        endpoint_url: str | None = None,
        region_name: str | None = None,
        prefix: str = "code-video-studio",
        client=None,
    ):
        if not bucket:
            raise RuntimeError("S3 存储需要配置 CVS_S3_BUCKET")
        self.bucket = bucket
        self.namespace = namespace.strip("/")
        self.prefix = prefix.strip("/")
        self.cache_root = (cache_root / self.namespace).resolve()
        self.cache_root.mkdir(parents=True, exist_ok=True)
        if client is None:
            import boto3

            client = boto3.client("s3", endpoint_url=endpoint_url or None, region_name=region_name or None)
        self.client = client

    def _object_key(self, key: str) -> str:
        clean = key.strip("/")
        parts = [part for part in (self.prefix, self.namespace, clean) if part]
        return "/".join(parts)

    def _uri(self, key: str) -> str:
        return f"s3://{self.bucket}/{self._object_key(key)}"

    def put_file(self, source: Path, key: str, content_type: str | None = None) -> str:
        extra = {"ContentType": content_type} if content_type else None
        if extra:
            self.client.upload_file(str(source), self.bucket, self._object_key(key), ExtraArgs=extra)
        else:
            self.client.upload_file(str(source), self.bucket, self._object_key(key))
        return self._uri(key)

    def materialize_uri(self, uri: str) -> Path:
        prefix = f"s3://{self.bucket}/"
        if not uri.startswith(prefix):
            raise ValueError("对象 URI 不属于当前 S3 桶")
        object_key = uri.removeprefix(prefix)
        return self._download(object_key)

    def materialize_key(self, key: str) -> Path:
        return self._download(self._object_key(key))

    def _download(self, object_key: str) -> Path:
        digest = hashlib.sha256(object_key.encode()).hexdigest()[:20]
        suffix = Path(object_key).suffix
        destination = self.cache_root / f"{digest}{suffix}"
        if not destination.is_file():
            temporary = destination.with_suffix(destination.suffix + ".download")
            self.client.download_file(self.bucket, object_key, str(temporary))
            temporary.replace(destination)
        return destination

    def delete_uri(self, uri: str) -> None:
        prefix = f"s3://{self.bucket}/"
        if not uri.startswith(prefix):
            raise ValueError("对象 URI 不属于当前 S3 桶")
        self.client.delete_object(Bucket=self.bucket, Key=uri.removeprefix(prefix))


def storage_from_env(namespace: str, local_root: Path) -> ObjectStorage:
    backend = os.environ.get("CVS_STORAGE_BACKEND", "local").strip().lower()
    if backend == "local":
        return LocalObjectStorage(local_root)
    if backend != "s3":
        raise RuntimeError("CVS_STORAGE_BACKEND 只能是 local 或 s3")
    cache_root = Path(os.environ.get("CVS_CACHE_DIR", local_root.parent / "cache"))
    return S3ObjectStorage(
        os.environ.get("CVS_S3_BUCKET", ""),
        namespace,
        cache_root,
        endpoint_url=os.environ.get("CVS_S3_ENDPOINT"),
        region_name=os.environ.get("CVS_S3_REGION"),
        prefix=os.environ.get("CVS_S3_PREFIX", "code-video-studio"),
    )
