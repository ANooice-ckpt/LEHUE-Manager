import os
import sqlite3
import zipfile
from contextlib import closing

import pytest

from test_web_admin import _reload_stack


@pytest.fixture
def runtime(monkeypatch, tmp_path):
    config, database, identities, _, admin, _ = _reload_stack(monkeypatch, str(tmp_path / "runtime"))
    from app.core import state_bundle
    from app.modules.gps import service as gps
    uid = admin.add_candidate({}, "pi")
    with database.db() as conn:
        conn.execute("INSERT INTO participants(participant_id,secret_salt,secret_hash,created_at_utc) VALUES('011','','','now')")
    gps.ingest("011", {"_type": "location", "_id": "before", "lat": 39, "lon": 116, "tst": 1790000000}, None, None)
    return config.settings, database, identities, admin, state_bundle, gps, uid


def test_online_cut(runtime, monkeypatch, tmp_path):
    settings, _, _, admin, bundles, gps, uid = runtime
    original = bundles._copy_database

    def interleave(source, destination, **kwargs):
        original(source, destination, **kwargs)
        if destination.name == bundles.DB_NAMES[0]:
            admin.promote_candidate(uid, {"participant_id": "001"}, "pi")
            gps.ingest("011", {"_type": "location", "_id": "after", "lat": 40, "lon": 115, "tst": 1790000010}, None, None)

    monkeypatch.setattr(bundles, "_copy_database", interleave)
    path = bundles.create_state_bundle(tmp_path / "during.zip")
    info = bundles.inspect_state_bundle(path)
    assert info["counts"]["raw_events"] == 1
    assert info["counts"]["study_subjects"] == 0
    with zipfile.ZipFile(path) as z:
        assert sum(len(z.read(n).splitlines()) for n in z.namelist() if n.startswith("gps_raw/")) == 1
        identity = z.extract(bundles.DB_NAMES[1], tmp_path / "check")
        with closing(sqlite3.connect(identity)) as c:
            assert c.execute("SELECT linked_participant_id FROM candidates").fetchone()[0] is None
    assert sum(len(p.read_bytes().splitlines()) for p in settings.raw_archive_dir.glob("*.jsonl")) == 2


def test_inconsistent_binding_does_not_replace_last_good_backup(runtime, tmp_path):
    _, _, identities, _, bundles, _, uid = runtime
    good = bundles.create_state_bundle(tmp_path / "last.zip")
    before = good.read_bytes()
    with identities.identity_db() as c:
        c.execute("UPDATE candidates SET linked_participant_id='001' WHERE candidate_uid=?", (uid,))
    with pytest.raises(ValueError, match="binding"):
        bundles.create_state_bundle(good)
    assert good.read_bytes() == before


def test_missing_gps_file_and_repacked_archive_rejected(runtime, tmp_path):
    settings, _, _, _, bundles, _, _ = runtime
    original = bundles.create_state_bundle(tmp_path / "good.zip")
    with zipfile.ZipFile(original) as src, zipfile.ZipFile(tmp_path / "bad.zip", "w") as dst:
        for name in src.namelist():
            if not name.startswith("gps_raw/"):
                dst.writestr(name, src.read(name))
    with pytest.raises(ValueError, match="GPS"):
        bundles.inspect_state_bundle(tmp_path / "bad.zip")
    next(settings.raw_archive_dir.glob("*.jsonl")).unlink()
    with pytest.raises(ValueError, match="GPS"):
        bundles.create_state_bundle(tmp_path / "missing.zip")


def test_second_database_failure_reverts_installed_files(runtime, monkeypatch, tmp_path):
    settings, database, identities, admin, bundles, _, uid = runtime
    archive = bundles.create_state_bundle(tmp_path / "good.zip")
    admin.promote_candidate(uid, {"participant_id": "001"}, "pi")
    original_replace = os.replace
    calls = []

    def fail_once(src, dst):
        if dst == settings.identity_db_path and not calls:
            calls.append("failed")
            raise OSError("simulated restore interruption")
        return original_replace(src, dst)

    monkeypatch.setattr(os, "replace", fail_once)
    with pytest.raises(OSError, match="simulated"):
        bundles.restore_state_bundle(archive, tmp_path / "rollbacks")
    assert calls
    with database.db() as c, identities.identity_db() as identity:
        assert c.execute("SELECT participant_id FROM study_subjects").fetchone()[0] == "001"
        assert identity.execute("SELECT linked_participant_id FROM candidates").fetchone()[0] == "001"
    assert next(settings.raw_archive_dir.glob("*.jsonl")).read_bytes()


def test_interrupted_restore_preserves_previous_marker_and_can_be_repeated(runtime, tmp_path):
    settings, database, _, _, bundles, _, _ = runtime
    source = bundles.create_state_bundle(tmp_path / "good.zip")
    marker = settings.data_dir / ".restore-in-progress"
    marker.write_bytes(b'{"original": "original-path"}')
    settings.identity_db_path.unlink()
    with bundles._restore_lock(), pytest.raises(ValueError, match="restore lock"):
        bundles.restore_state_bundle(source, tmp_path / "before")
    assert marker.is_file()
    saved, _ = bundles.restore_state_bundle(source, tmp_path / "before")
    assert (saved / marker.name).read_bytes() == b'{"original": "original-path"}'
    assert not marker.exists()
    assert settings.identity_db_path.is_file()
    with database.db() as c:
        assert c.execute("SELECT COUNT(*) FROM raw_events").fetchone()[0] == 1
