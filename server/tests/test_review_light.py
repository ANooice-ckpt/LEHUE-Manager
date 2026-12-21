"""Raw identity, upload races and content checks using only synthetic data."""
import hashlib
import json
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Barrier
from types import SimpleNamespace

import pytest

from app.modules.light.storage import LightObjectHead
from test_p0_lighting_identity import (
    DAY, NEXT_DAY, _oss, _prepare, _rows, full_day, runtime,
)


@pytest.mark.parametrize("bad_time", ["", "unknown"])
def test_one_bad_timestamp_does_not_hide_a_wrong_day(runtime, full_day, bad_time):
    _, _, light = runtime
    raw = full_day.read_bytes().replace(b"2026-09-10 08:00:00", bad_time.encode())
    wrong = light.store_upload("001", NEXT_DAY, full_day.name, raw, "pi")
    assert wrong["parse_error"] == light.CONTENT_DATE_WARNING and not light.is_eligible(wrong)
    correct = light.store_upload("001", DAY, full_day.name, raw, "pi")
    assert correct["records_valid"] == 7199 and light.is_eligible(correct)


def test_summary_and_repeated_timestamps_do_not_complete_a_day(runtime):
    _, _, light = runtime
    summary = b"Photopic Lux,Melanopic\n" + b"100,80\n" * 6480
    result = light.store_upload("001", DAY, "summary.csv", summary, "pi")
    assert result["parse_error"] and not light.is_eligible(result)
    duplicated = (
        b"Modify Time,Photopic Lux,Melanopic,Is Saturate\n"
        + b"2026-09-10 08:00:00,100,80,No\n" * 7199
        + b"2026-09-10 19:00:00,100,80,No\n"
    )
    result = light.store_upload("001", DAY, "duplicate.csv", duplicated, "pi")
    assert result["records_total"] == 7200 and result["records_valid"] == 2
    assert result["quality"] == "insufficient" and not light.is_eligible(result)


def test_formal_spectrum_check_preserves_summary_and_warns_in_teaching(monkeypatch, runtime, full_day):
    config, dbmod, light = runtime
    # Only the policy flag changes. Storage and both databases stay in tmp_path.
    monkeypatch.setattr(light, "settings", SimpleNamespace(**{**vars(config.settings), "runtime_env": "prod"}))
    summary = light.store_upload_path("001", DAY, full_day.name, full_day, "pi")
    assert summary["parse_error"] and not light.is_eligible(summary)
    assert light.portal_light_state("001", DAY)["status"] == "needs_review"
    assert light.get_light_storage()._path(_rows(dbmod)[0]["object_key"]).read_bytes() == full_day.read_bytes()
    practice = light.store_upload_path("002", DAY, full_day.name, full_day, "pi", is_test=True)
    assert "完整光谱" in practice["parse_error"] and not light.is_eligible(practice)
    data = full_day.read_text().splitlines()
    header = data[0] + "".join(f",{w} nm" for w in range(380, 781, 10))
    body = "\n".join(line + ",0.001" * 41 for line in data[1:])
    raw = (header + "\n" + body).encode()
    good = light.store_upload("001", DAY, "full.csv", raw, "pi")
    assert good["records_valid"] == 7200 and light.is_eligible(good)
    assert light.portal_light_state("001", DAY)["status"] == "done"
    bad = light.parse_light_bytes("missing.csv", raw.replace(b"0.001", b"", 41 * 721), DAY)
    assert bad["parse_error"]


def test_repeated_blocks_and_timezone_dates(tmp_path):
    from app.modules.light.parser import parse_file
    path = tmp_path / "blocks.csv"
    start = datetime(2026, 9, 9, 23)
    with path.open("w", encoding="utf-8") as output:
        for i in range(6480):
            stamp = (start + timedelta(seconds=10 * i)).isoformat() + "Z"
            output.write(f"File Name,{i}\nModify Time,{stamp}\nPhotopic Lux,100\nMelanopic,80\nIs Saturate,No\n")
            output.write("Spectrum" + ",0.001" * 32 + "\n")
    result = parse_file(path.name, path, DAY, study_timezone="Asia/Shanghai", require_spectrum=True)
    assert not result["parse_error"] and result["records_valid"] == 6480
    assert result["record_start"] == "2026-09-10T07:00:00"


@pytest.mark.parametrize("epoch_1904", [0, 1])
def test_streamed_xlsx_style_dates_and_shared_strings(tmp_path, epoch_1904):
    from app.modules.light.parser import parse_file
    path = tmp_path / "data.xlsx"
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    epoch = datetime(1904, 1, 1) if epoch_1904 else datetime(1899, 12, 30)
    serial = (datetime(2026, 9, 10, 8) - epoch).total_seconds() / 86400
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("xl/workbook.xml", f'<workbook {ns}><workbookPr date1904="{epoch_1904}"/></workbook>')
        archive.writestr("xl/styles.xml", f'<styleSheet {ns}><cellXfs><xf numFmtId="0"/><xf numFmtId="22"/></cellXfs></styleSheet>')
        archive.writestr("xl/sharedStrings.xml", f'<sst {ns}><si><t>Modify Time</t></si><si><t>Photopic Lux</t></si><si><t>Melanopic</t></si></sst>')
        archive.writestr("xl/worksheets/sheet1.xml", f"""<worksheet {ns}><sheetData>
            <row><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c><c r="C1" t="s"><v>2</v></c></row>
            <row><c r="A2" s="1"><v>{serial}</v></c><c r="B2"><v>100</v></c><c r="C2"><v>80</v></c></row>
            <row><c r="A3" s="1"><v>{serial + 0.75}</v></c><c r="B3"><v>101</v></c><c r="C3"><v>81</v></c></row>
            </sheetData></worksheet>""")
    result = parse_file(path.name, path, DAY, study_timezone="Asia/Shanghai", require_spectrum=False)
    assert result["record_start"] == "2026-09-10T08:00:00"
    assert result["record_end"] == "2026-09-11T02:00:00"
    assert result["records_valid"] == 2 and not result["parse_error"]


def test_late_head_never_rewinds_qc_or_signs_a_canonical_key(monkeypatch, runtime, full_day, tmp_path):
    _, dbmod, light = runtime
    storage = _oss(monkeypatch, runtime, tmp_path)
    uid = _prepare(light, full_day, DAY)["upload_uid"]
    stage = _rows(dbmod)[0]
    assert stage["prepared_at_utc"] and not stage["uploaded_at_utc"] and not stage["verified_at_utc"]
    storage.save(full_day, stage["object_key"])
    original_head = storage.head

    def delayed_head(key):
        response = original_head(key)
        monkeypatch.setattr(storage, "head", original_head)
        assert light.complete_direct_upload("001", uid)["status"] == "qc"
        return response

    monkeypatch.setattr(storage, "head", delayed_head)
    retry = _prepare(light, full_day, DAY)
    assert retry["status"] == "qc" and "upload_url" not in retry
    committed = _rows(dbmod)[0]
    assert committed["upload_status"] == "qc" and committed["object_key"] != stage["object_key"]
    assert committed["uploaded_at_utc"] and committed["verified_at_utc"]
    storage._path(stage["object_key"]).write_bytes(b"late PUT to an old temporary key")
    assert storage._path(committed["object_key"]).read_bytes() == full_day.read_bytes()
    assert light.rerun_qc(uid)["status"] == "qc"
    assert light.complete_direct_upload("001", uid)["duplicate"]
    assert _rows(dbmod) == [committed]


def test_metadata_matching_damaged_object_can_be_retried(monkeypatch, runtime, full_day, tmp_path):
    _, dbmod, light = runtime
    storage = _oss(monkeypatch, runtime, tmp_path)
    uid = _prepare(light, full_day, DAY)["upload_uid"]
    stage = _rows(dbmod)[0]["object_key"]
    storage.save(full_day, stage)
    actual = full_day.read_bytes()
    storage._path(stage).write_bytes(actual.replace(b",100,", b",999,"))
    original_head = storage.head
    claim = LightObjectHead(len(actual), hashlib.sha256(actual).hexdigest())
    monkeypatch.setattr(storage, "head", lambda key: claim if key == stage else original_head(key))
    assert _prepare(light, full_day, DAY)["status"] == "uploaded"
    with pytest.raises(ValueError, match="校验失败"):
        light.complete_direct_upload("001", uid)
    retry = _prepare(light, full_day, DAY)
    assert retry["upload_uid"] == uid and not retry["uploaded"] and retry["upload_url"]
    next_stage = _rows(dbmod)[0]["object_key"]
    assert next_stage != stage and storage.exists(stage)
    storage.save(full_day, next_stage)
    assert light.is_eligible(light.complete_direct_upload("001", uid))
    assert len(_rows(dbmod)) == 1
    with dbmod.db() as conn:
        assert stage in conn.execute("SELECT detail_json FROM audit_log WHERE entity_id=?", (uid,)).fetchone()[0]


def test_admin_retry_finishes_pending_without_registering_twice(monkeypatch, runtime, full_day, tmp_path):
    _, dbmod, light = runtime
    storage = _oss(monkeypatch, runtime, tmp_path)
    uid = _prepare(light, full_day, DAY)["upload_uid"]
    result = light.store_upload_path("001", DAY, full_day.name, full_day, "admin:pi")
    assert result["upload_uid"] == uid and not result["duplicate"] and light.is_eligible(result)
    assert light.complete_direct_upload("001", uid)["duplicate"]
    stored, = _rows(dbmod)
    assert storage._path(stored["object_key"]).read_bytes() == full_day.read_bytes()


def test_legacy_put_survives_a_transient_error_and_keeps_first_upload_time(monkeypatch, runtime, full_day, tmp_path):
    _, dbmod, light = runtime
    storage = _oss(monkeypatch, runtime, tmp_path)
    uid = _prepare(light, full_day, DAY)["upload_uid"]
    old_key = f"raw/lighting/001/{DAY}/{uid}.csv"
    with dbmod.db() as conn:
        conn.execute("UPDATE lighting_files SET object_key=?,stored_path=?,prepared_at_utc='',uploaded_at_utc='old-reservation'", (old_key, old_key))
    storage.save(full_day, old_key)
    modified = "2026-09-11T02:01:00Z"
    original = storage.head
    def head(key):
        result = original(key)
        return LightObjectHead(result.size_bytes, result.sha256, modified)
    monkeypatch.setattr(storage, "head", head)
    assert _prepare(light, full_day, DAY)["uploaded_at_utc"] == modified
    with monkeypatch.context() as transient:
        def fail_download(key):
            raise OSError("transient storage failure")
        transient.setattr(storage, "download_to_temp", fail_download)
        with pytest.raises(OSError):
            light.complete_direct_upload("001", uid)
    interrupted, = _rows(dbmod)
    assert interrupted["upload_status"] == "uploaded" and not interrupted["verified_at_utc"]
    completed = light.rerun_qc(uid)
    assert completed["uploaded_at_utc"] == modified and completed["verified_at_utc"]
    assert light.is_eligible(completed)
    assert storage.exists(old_key) and _rows(dbmod)[0]["object_key"] != old_key


def test_concurrent_completes_publish_only_one_object(monkeypatch, runtime, full_day, tmp_path):
    _, dbmod, light = runtime
    storage = _oss(monkeypatch, runtime, tmp_path)
    uid = _prepare(light, full_day, DAY)["upload_uid"]
    storage.save(full_day, _rows(dbmod)[0]["object_key"])
    original_save = storage.save
    both_saved = Barrier(2)

    def concurrent_save(path, key):
        head = original_save(path, key)
        both_saved.wait(timeout=10)
        return head

    monkeypatch.setattr(storage, "save", concurrent_save)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: light.complete_direct_upload("001", uid), range(2)))
    assert all(item["status"] == "qc" for item in results)
    assert sum(item["duplicate"] for item in results) == 1
    stored, = _rows(dbmod)
    assert list(storage.root.rglob("*.csv")) == [storage._path(stored["object_key"])]


def test_abandon_is_audited_non_destructive_and_retry_uses_fresh_key(monkeypatch, runtime, full_day, tmp_path):
    _, dbmod, light = runtime
    storage = _oss(monkeypatch, runtime, tmp_path)
    uid = _prepare(light, full_day, DAY)["upload_uid"]
    old_key = _rows(dbmod)[0]["object_key"]
    storage.save(full_day, old_key)
    with pytest.raises(ValueError):
        light.abandon_pending(uid, "pi", "  ")
    assert light.abandon_pending(uid, "pi", "wrong transfer")["status"] == "abandoned"
    assert light.best_for_date("001", DAY) is None
    assert light.list_uploads("001")[0]["upload_status"] == "abandoned"
    with pytest.raises(ValueError):
        light.complete_direct_upload("001", uid)
    with pytest.raises(ValueError):
        light.rerun_qc(uid)
    with dbmod.db() as conn:
        audit = conn.execute("SELECT * FROM audit_log WHERE action='lighting.abandon' AND entity_id=?", (uid,)).fetchone()
        assert audit["operator_username"] == "pi" and json.loads(audit["detail_json"])["reason"] == "wrong transfer"
    retry = _prepare(light, full_day, DAY)
    assert retry["upload_uid"] == uid and retry["status"] == "pending"
    key = _rows(dbmod)[0]["object_key"]
    assert key != old_key and storage._path(old_key).read_bytes() == full_day.read_bytes()
    with pytest.raises(ValueError):
        light.complete_direct_upload("001", uid)
    storage.save(full_day, key)
    assert light.is_eligible(light.complete_direct_upload("001", uid))
    with pytest.raises(ValueError):
        light.abandon_pending(uid, "pi", "already complete")
    with dbmod.db() as conn:
        conn.execute("UPDATE study_subjects SET status='completed'")
    assert light.is_eligible(light.rerun_qc(uid))


def test_abandon_during_qc_prevents_stale_publication_even_after_restart(monkeypatch, runtime, full_day, tmp_path):
    _, dbmod, light = runtime
    storage = _oss(monkeypatch, runtime, tmp_path)
    uid = _prepare(light, full_day, DAY)["upload_uid"]
    key = _rows(dbmod)[0]["object_key"]
    storage.save(full_day, key)
    parse = light._parse_qc

    def after_parse(*args, **kwargs):
        result = parse(*args, **kwargs)
        assert _rows(dbmod)[0]["upload_status"] == "uploaded"
        light.abandon_pending(uid, "pi", "aborted after transfer")
        assert _prepare(light, full_day, DAY)["status"] == "pending"
        return result

    monkeypatch.setattr(light, "_parse_qc", after_parse)
    with pytest.raises(ValueError):
        light.complete_direct_upload("001", uid)
    row, = _rows(dbmod)
    assert row["upload_status"] == "pending" and row["object_key"] != key
    assert storage.exists(key) and not row["verified_at_utc"]


@pytest.mark.parametrize("change", ["completed", "token", "date", "phase"])
def test_portal_status_is_rechecked_after_storage_io(monkeypatch, runtime, full_day, tmp_path, change):
    from app.modules.participant import service as portal
    _, dbmod, light = runtime
    storage = _oss(monkeypatch, runtime, tmp_path)
    token = portal.generate_portal_token("001")
    monkeypatch.setattr(portal, "local_today", lambda: datetime.fromisoformat(NEXT_DAY).date())
    uid = portal.prepare_lighting_direct(token, DAY, full_day.name, full_day.stat().st_size,
                                         hashlib.sha256(full_day.read_bytes()).hexdigest())["upload_uid"]
    key = _rows(dbmod)[0]["object_key"]
    storage.save(full_day, key)
    save = storage.save

    def change_while_saving(path, new_key):
        head = save(path, new_key)
        with dbmod.db() as conn:
            conn.execute({
                "completed": "UPDATE study_subjects SET status='completed'",
                "token": "UPDATE study_subjects SET portal_token_id='rotated' WHERE participant_id='001'",
                "date": "UPDATE study_subjects SET final_end='2026-09-09'",
                "phase": "UPDATE study_subjects SET status='scheduled'",
            }[change])
        return head

    monkeypatch.setattr(storage, "save", change_while_saving)
    with pytest.raises(LookupError if change == "token" else ValueError):
        portal.complete_lighting_direct(token, uid)
    row, = _rows(dbmod)
    assert row["upload_status"] == "uploaded" and not row["verified_at_utc"]
    assert list(storage.root.rglob("*.csv")) == [storage._path(key)]


def test_teaching_cannot_cross_into_exposure_while_local_upload_is_processing(monkeypatch, runtime, full_day):
    from app.modules.participant import service as portal
    _, dbmod, light = runtime
    with dbmod.db() as conn:
        conn.execute("UPDATE study_subjects SET status='scheduled',preparation_started_at_utc='2026-09-09'")
    token = portal.generate_portal_token("001")
    monkeypatch.setattr(portal, "local_today", lambda: datetime.fromisoformat(DAY).date())
    parse = light._parse_qc

    def begin_study(*args, **kwargs):
        with dbmod.db() as conn:
            conn.execute("UPDATE study_subjects SET status='running'")
        return parse(*args, **kwargs)

    monkeypatch.setattr(light, "_parse_qc", begin_study)
    with pytest.raises(ValueError):
        portal.submit_lighting_path(token, DAY, full_day.name, full_day)
    assert not _rows(dbmod)


def test_abandoned_cannot_resume_after_closeout_and_pending_is_listed_first(monkeypatch, runtime, full_day, tmp_path):
    _, dbmod, light = runtime
    _oss(monkeypatch, runtime, tmp_path)
    uid = _prepare(light, full_day, DAY)["upload_uid"]
    with dbmod.db() as conn:
        conn.executemany(
            """INSERT INTO lighting_files(upload_uid,participant_id,date_local,original_filename,stored_path,
                file_size_bytes,sha256,uploaded_at_utc,parser_version,quality)
               VALUES(?,'001',?,'later.csv','mock',1,?,'now','v4','insufficient')""",
            ((f"later{i}", NEXT_DAY, str(i)) for i in range(1000)),
        )
    assert light.list_uploads()[0]["upload_uid"] == uid
    light.abandon_pending(uid, "pi", "no longer needed")
    with dbmod.db() as conn:
        conn.execute("UPDATE study_subjects SET status='completed'")
    with pytest.raises(ValueError):
        _prepare(light, full_day, DAY)
    with pytest.raises(ValueError):
        light.store_upload_path("001", DAY, full_day.name, full_day, "admin:pi")
    assert _rows(dbmod)[0]["upload_status"] == "abandoned"
