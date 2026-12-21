"""Offline CLI checks for optional verification of canonical Lighting bytes."""
import hashlib
import importlib
import json
import sys
from dataclasses import replace

import pytest

from test_test_snapshot import _stack


@pytest.fixture
def inspector(monkeypatch, tmp_path):
    config, _, _, _, _ = _stack(monkeypatch, tmp_path)
    import scripts.test_snapshot as script
    importlib.reload(script)
    from app.modules.light import storage
    test_oss = replace(config.settings, light_storage_backend="oss", oss_bucket="test-light",
                       oss_bucket_test="test-light", oss_bucket_prod="prod-light",
                       oss_endpoint="https://unit.invalid", oss_credential_mode="ecs_ram_role")
    monkeypatch.setattr(config, "settings", test_oss)
    monkeypatch.setattr(script, "settings", test_oss)
    raw = b"abc" * 400000
    files = {}
    calls = []

    class Bucket:
        def get_object_to_file(self, key, destination):
            from pathlib import Path
            assert not any(path.exists() for path in calls)
            path = Path(destination)
            calls.append(path)
            if key == "missing":
                path.write_bytes(b"partial")
                raise OSError("synthetic private diagnostic")
            path.write_bytes(files[key])

    monkeypatch.setattr(storage, "oss_bucket", lambda *a, **kw: Bucket())
    refs = []
    monkeypatch.setattr(script, "inspect_state_bundle", lambda path: {"lighting_canonical_objects": refs})
    monkeypatch.setattr(sys, "argv", ["test_snapshot.py", "inspect", str(tmp_path / "unit.zip")])

    def add(key, **kwargs):
        refs.append({"upload_uid": key, "object_key": key, "size": len(raw),
                     "sha256": hashlib.sha256(raw).hexdigest(), "storage_backend": "oss",
                     "bucket": "test-light", "upload_status": "qc", **kwargs})
        files[key] = raw

    return script, add, files, calls


def test_inspect_only_contacts_oss_on_request(inspector, capsys):
    script, add, files, calls = inspector
    add("valid")
    add("incomplete", upload_status="pending")
    add("unconfirmed", upload_status="uploaded")
    add("local", storage_backend="local")
    script.main()
    assert "object_verification" not in json.loads(capsys.readouterr().out)
    assert not calls
    sys.argv.append("--verify-objects")
    script.main()
    result = json.loads(capsys.readouterr().out)["object_verification"]
    assert result == {"verified": 1, "failed": 0, "failures": [],
                      "skipped": {"local": 1, "pending": 1, "uploaded": 1}}
    assert len(calls) == 1 and not calls[0].exists()


def test_verify_objects_checks_bytes_and_cleans_failed_downloads(inspector, capsys):
    script, add, files, calls = inspector
    add("missing")
    add("short")
    files["short"] = b"abc"
    add("corrupt")
    files["corrupt"] = files["corrupt"][:-1] + b"!"
    add("other", bucket="prod-light")
    add("valid")
    sys.argv.append("--verify-objects")
    with pytest.raises(SystemExit) as exc:
        script.main()
    assert exc.value.code == 1
    output = capsys.readouterr().out
    assert "synthetic private diagnostic" not in output
    result = json.loads(output)["object_verification"]
    assert result["verified"] == 1 and result["failed"] == 4
    assert {r["upload_uid"]: r["reason"] for r in result["failures"]} == {
        "missing": "unreadable", "short": "size_mismatch",
        "corrupt": "sha256_mismatch", "other": "oss_bucket_mismatch",
    }
    assert len(calls) == 4 and not any(path.exists() for path in calls)


def test_verify_objects_uses_statuses_from_validated_state_bundle(inspector, monkeypatch, tmp_path, capsys):
    from app.core import db, state_bundle
    script, add, files, calls = inspector
    monkeypatch.setattr(state_bundle, "settings", script.settings)
    monkeypatch.setattr(script, "inspect_state_bundle", state_bundle.inspect_state_bundle)
    with db.db() as conn:
        conn.execute("INSERT INTO study_subjects(participant_id,created_at_utc,updated_at_utc) VALUES('001','now','now')")
        for n, status in enumerate(("qc", "pending", "uploaded"), start=1):
            add(status)
            data = files[status]
            conn.execute("""INSERT INTO lighting_files(
                    upload_uid,participant_id,date_local,original_filename,stored_path,storage_backend,
                    object_key,file_size_bytes,sha256,uploaded_at_utc,parser_version,quality,upload_status)
                VALUES(?,'001',?,'unit.csv','unit','oss',?,?,?,'now','v1','valid',?)""",
                (status, f"2026-12-0{n}", status, len(data), hashlib.sha256(data).hexdigest(), status))
    bundle = state_bundle.create_state_bundle(tmp_path / "real.zip")
    monkeypatch.setattr(sys, "argv", ["test_snapshot.py", "inspect", str(bundle), "--verify-objects"])
    script.main()
    result = json.loads(capsys.readouterr().out)["object_verification"]
    assert result["verified"] == 1 and result["failed"] == 0
    assert result["skipped"] == {"local": 0, "pending": 1, "uploaded": 1}
    assert len(calls) == 1 and not calls[0].exists()
