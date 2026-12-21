import os
import hashlib
import uuid
from types import SimpleNamespace

import pytest

from app.modules.light.storage import LocalLightStorage, OSSLightStorage


def test_local_light_storage_round_trip(tmp_path):
    source = tmp_path / "source.csv"
    source.write_bytes(b"Photopic Lux,Melanopic\n100,80\n")
    storage = LocalLightStorage(tmp_path / "canonical")
    key = "raw/lighting/001/2026-08-11/light_test.csv"

    saved = storage.save(source, key)
    assert saved.size_bytes == source.stat().st_size
    assert storage.exists(key)
    assert storage.head(key).size_bytes == source.stat().st_size

    downloaded = storage.download_to_temp(key)
    try:
        assert downloaded.read_bytes() == source.read_bytes()
    finally:
        downloaded.unlink(missing_ok=True)

    storage.delete(key)
    assert not storage.exists(key)


def test_oss_presign_pins_actual_content_type_and_metadata():
    class FakeBucket:
        def sign_url(self, method, key, expires, **kwargs):
            self.call = (method, key, expires, kwargs)
            return "https://bucket.oss-cn-test.aliyuncs.com/object?redacted-signature"

    storage = OSSLightStorage.__new__(OSSLightStorage)
    storage.public_bucket = FakeBucket()
    signed = storage.presign_put("raw/lighting/test.csv", "a" * 64, 300)

    assert signed["headers"] == {
        "Content-Type": "application/octet-stream",
        "x-oss-meta-sha256": "a" * 64,
    }
    assert storage.public_bucket.call[3]["headers"] == signed["headers"]


def test_oss_server_save_attaches_hash_and_reads_object_time(tmp_path):
    source = tmp_path / "sample.csv"
    source.write_bytes(b"synthetic spectrum")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    key = "raw/lighting/001/2026-09-10/light_sample.csv"

    class FakeBucket:
        def put_object_from_file(self, object_key, path, headers):
            assert object_key == key and path == str(source)
            assert headers == {"x-oss-meta-sha256": digest}
            self.headers = headers

        def head_object(self, object_key):
            assert object_key == key
            return SimpleNamespace(content_length=source.stat().st_size, headers=self.headers, last_modified=1700000000)

    storage = OSSLightStorage.__new__(OSSLightStorage)
    storage.bucket = FakeBucket()
    result = storage.save(source, key)
    assert result.sha256 == digest and result.modified_at_utc == "2023-11-14T22:13:20Z"


@pytest.mark.skipif(os.getenv("RUN_OSS_INTEGRATION") != "1", reason="real OSS integration is opt-in")
def test_real_oss_round_trip(tmp_path):
    storage = OSSLightStorage(os.environ["OSS_BUCKET_TEST"])
    source = tmp_path / "source.csv"
    source.write_bytes(b"LEHUE OSS integration test\n")
    key = f"integration-test/lighting/{uuid.uuid4().hex}.csv"
    try:
        import requests
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        signed = storage.presign_put(key, digest, 300)
        assert signed["headers"]["Content-Type"] == "application/octet-stream"
        response = requests.put(signed["url"], data=source.read_bytes(), headers=signed["headers"], timeout=30)
        response.raise_for_status()
        assert storage.exists(key)
        assert storage.head(key).size_bytes == source.stat().st_size
        assert storage.head(key).sha256 == digest
        downloaded = storage.download_to_temp(key)
        try:
            assert downloaded.read_bytes() == source.read_bytes()
        finally:
            downloaded.unlink(missing_ok=True)
    finally:
        storage.delete(key)
