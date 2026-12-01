from pathlib import Path

from app.storage import LocalObjectStorage, S3ObjectStorage


class FakeS3Client:
    def __init__(self):
        self.objects: dict[tuple[str, str], bytes] = {}
        self.extra_args: dict[tuple[str, str], dict] = {}

    def upload_file(self, filename, bucket, key, ExtraArgs=None):
        self.objects[(bucket, key)] = Path(filename).read_bytes()
        self.extra_args[(bucket, key)] = ExtraArgs or {}

    def download_file(self, bucket, key, filename):
        Path(filename).write_bytes(self.objects[(bucket, key)])

    def delete_object(self, *, Bucket, Key):
        self.objects.pop((Bucket, Key), None)


def test_local_object_storage_rejects_path_traversal(tmp_path):
    storage = LocalObjectStorage(tmp_path / "objects")
    source = tmp_path / "source.txt"
    source.write_text("safe", encoding="utf-8")

    uri = storage.put_file(source, "project/file.txt", "text/plain")

    assert storage.materialize_uri(uri).read_text() == "safe"
    assert storage.materialize_key("project/file.txt").read_text() == "safe"
    try:
        storage.materialize_key("../outside.txt")
    except ValueError:
        pass
    else:
        raise AssertionError("path traversal should be rejected")


def test_s3_object_storage_upload_download_cache_and_delete(tmp_path):
    client = FakeS3Client()
    storage = S3ObjectStorage(
        "studio-bucket", "assets", tmp_path / "cache",
        prefix="tenant-data", client=client,
    )
    source = tmp_path / "picture.png"
    source.write_bytes(b"image-data")

    uri = storage.put_file(source, "project-1/asset.png", "image/png")
    source.unlink()
    materialized = storage.materialize_uri(uri)

    assert uri == "s3://studio-bucket/tenant-data/assets/project-1/asset.png"
    assert materialized.read_bytes() == b"image-data"
    assert client.extra_args[("studio-bucket", "tenant-data/assets/project-1/asset.png")] == {
        "ContentType": "image/png"
    }
    storage.delete_uri(uri)
    assert client.objects == {}
