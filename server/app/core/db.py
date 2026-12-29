from __future__ import annotations

import logging
import sqlite3
from contextlib import contextmanager

# Compatibility for scripts that previously called the preparation checks here.
from app.modules.study.readiness import preparation_gps_received, refresh_subject_ready

from .config import settings
from app.modules.gps.coverage import install_schema as install_gps_coverage_schema

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS participants (
    participant_id TEXT PRIMARY KEY,
    secret_salt TEXT NOT NULL,
    secret_hash TEXT NOT NULL,
    secret_ciphertext TEXT NOT NULL DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS raw_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    participant_id TEXT NOT NULL,
    event_uid TEXT NOT NULL,
    owntracks_event_id TEXT,
    message_type TEXT NOT NULL,
    recorded_at_utc TEXT,
    created_at_utc TEXT,
    received_at_utc TEXT NOT NULL,
    headers_user TEXT,
    headers_device TEXT,
    raw_json TEXT NOT NULL,
    ingest_issue TEXT NOT NULL DEFAULT '',
    archive_ok INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY(participant_id) REFERENCES participants(participant_id),
    UNIQUE(participant_id, event_uid)
);

CREATE INDEX IF NOT EXISTS idx_raw_participant_received
ON raw_events(participant_id, received_at_utc);

CREATE TABLE IF NOT EXISTS gps_locations (
    raw_event_id INTEGER PRIMARY KEY,
    participant_id TEXT NOT NULL,
    recorded_at_utc TEXT NOT NULL,
    created_at_utc TEXT,
    received_at_utc TEXT NOT NULL,
    lat REAL NOT NULL,
    lon REAL NOT NULL,
    accuracy_m REAL,
    altitude_m REAL,
    vertical_accuracy_m REAL,
    velocity_kmh REAL,
    course_deg REAL,
    battery_pct INTEGER,
    battery_status INTEGER,
    connection TEXT,
    monitoring_mode INTEGER,
    trigger TEXT,
    source TEXT,
    owntracks_tid TEXT,
    is_teaching INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY(raw_event_id) REFERENCES raw_events(id) ON DELETE CASCADE,
    FOREIGN KEY(participant_id) REFERENCES participants(participant_id)
);

CREATE INDEX IF NOT EXISTS idx_gps_participant_recorded
ON gps_locations(participant_id, recorded_at_utc);

CREATE INDEX IF NOT EXISTS idx_gps_latest_received
ON gps_locations(participant_id, rtrim(received_at_utc,'Z') DESC, raw_event_id DESC);

CREATE VIEW IF NOT EXISTS gps_usable_locations AS
SELECT * FROM gps_locations WHERE lat BETWEEN -90 AND 90 AND lon BETWEEN -180 AND 180
    AND (accuracy_m IS NULL OR accuracy_m BETWEEN 0 AND 1.7976931348623157e308);

CREATE TABLE IF NOT EXISTS study_subjects (
    participant_id TEXT PRIMARY KEY,
    candidate_uid TEXT,
    status TEXT NOT NULL DEFAULT 'scheduled',
    expected_start TEXT NOT NULL DEFAULT '',
    expected_end TEXT NOT NULL DEFAULT '',
    start_date TEXT NOT NULL DEFAULT '',
    end_date TEXT NOT NULL DEFAULT '',
    final_end TEXT NOT NULL DEFAULT '',
    pack_id TEXT NOT NULL DEFAULT '',
    assigned_ra TEXT NOT NULL DEFAULT '',
    latest_data_status TEXT NOT NULL DEFAULT '',
    valid_days INTEGER NOT NULL DEFAULT 0,
    completion_type TEXT NOT NULL DEFAULT '',
    compensation TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    awaiting_final_morning INTEGER NOT NULL DEFAULT 0,
    close_notes TEXT NOT NULL DEFAULT '',
    preparation_started_at_utc TEXT NOT NULL DEFAULT '',
    ready_at_utc TEXT NOT NULL DEFAULT '',
    delivery_method TEXT NOT NULL DEFAULT '',
    logistics_status TEXT NOT NULL DEFAULT '',
    tracking_number TEXT NOT NULL DEFAULT '',
    portal_token_id TEXT NOT NULL DEFAULT '',
    portal_token_salt TEXT NOT NULL DEFAULT '',
    portal_token_hash TEXT NOT NULL DEFAULT '',
    portal_token_ciphertext TEXT NOT NULL DEFAULT '',
    portal_token_created_at_utc TEXT NOT NULL DEFAULT '',
    created_at_utc TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS questionnaire_responses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    participant_id TEXT NOT NULL,
    date_local TEXT NOT NULL,
    study_day INTEGER NOT NULL DEFAULT 0,
    form_key TEXT NOT NULL,
    form_version TEXT NOT NULL DEFAULT 'test_v1',
    answers_json TEXT NOT NULL,
    submitted_at_utc TEXT NOT NULL,
    FOREIGN KEY(participant_id) REFERENCES study_subjects(participant_id) ON DELETE CASCADE,
    UNIQUE(participant_id, date_local, form_key)
);

CREATE INDEX IF NOT EXISTS idx_questionnaire_participant_date
ON questionnaire_responses(participant_id, date_local);

CREATE TABLE IF NOT EXISTS activity_diaries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    participant_id TEXT NOT NULL REFERENCES study_subjects(participant_id) ON DELETE CASCADE,
    date_local TEXT NOT NULL,
    study_day INTEGER NOT NULL,
    version TEXT NOT NULL,
    mode TEXT NOT NULL CHECK(mode IN ('evening','morning')),
    is_workday INTEGER NOT NULL CHECK(is_workday IN (0,1)),
    template_date TEXT NOT NULL DEFAULT '',
    segments_json TEXT NOT NULL,
    short_outings_json TEXT NOT NULL,
    outings_status TEXT NOT NULL CHECK(outings_status IN ('none','added','unknown','unreported')),
    outdoor_status TEXT,
    vehicle_status TEXT,
    client_started_at_utc TEXT NOT NULL,
    client_submitted_at_utc TEXT NOT NULL,
    submitted_at_utc TEXT NOT NULL,
    calendar_date_local TEXT NOT NULL,
    study_timezone TEXT NOT NULL,
    UNIQUE(participant_id, date_local)
);

CREATE TABLE IF NOT EXISTS lighting_files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    upload_uid TEXT NOT NULL UNIQUE,
    participant_id TEXT NOT NULL,
    date_local TEXT NOT NULL,
    calendar_date_local TEXT NOT NULL DEFAULT '',
    original_filename TEXT NOT NULL,
    stored_path TEXT NOT NULL,
    storage_backend TEXT NOT NULL DEFAULT 'local',
    object_key TEXT NOT NULL DEFAULT '',
    file_size_bytes INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    uploaded_at_utc TEXT NOT NULL,
    uploaded_by TEXT NOT NULL DEFAULT '',
    parser_version TEXT NOT NULL,
    records_expected INTEGER NOT NULL DEFAULT 7200,
    records_total INTEGER NOT NULL DEFAULT 0,
    records_valid INTEGER NOT NULL DEFAULT 0,
    records_saturated INTEGER NOT NULL DEFAULT 0,
    valid_pct REAL NOT NULL DEFAULT 0,
    quality TEXT NOT NULL,
    photopic_mean REAL,
    photopic_median REAL,
    photopic_max REAL,
    melanopic_mean REAL,
    melanopic_median REAL,
    melanopic_max REAL,
    parse_error TEXT NOT NULL DEFAULT '',
    upload_status TEXT NOT NULL DEFAULT 'qc',
    is_test INTEGER NOT NULL DEFAULT 0,
    record_start TEXT NOT NULL DEFAULT '',
    record_end TEXT NOT NULL DEFAULT '',
    coverage_minutes REAL,
    FOREIGN KEY(participant_id) REFERENCES study_subjects(participant_id) ON DELETE CASCADE,
    UNIQUE(participant_id, date_local, sha256)
);

CREATE INDEX IF NOT EXISTS idx_lighting_participant_date
ON lighting_files(participant_id, date_local, uploaded_at_utc);

CREATE TABLE IF NOT EXISTS lighting_hourly_qc (
    upload_uid TEXT PRIMARY KEY REFERENCES lighting_files(upload_uid) ON DELETE CASCADE,
    study_timezone TEXT NOT NULL,
    hours_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS device_packs (
    pack_id TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'available',
    current_participant_id TEXT NOT NULL DEFAULT '',
    light_serial TEXT NOT NULL DEFAULT '',
    ax3_serial TEXT NOT NULL DEFAULT '',
    issued_date TEXT NOT NULL DEFAULT '',
    expected_return_date TEXT NOT NULL DEFAULT '',
    returned_date TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    updated_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS device_assignments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    participant_id TEXT NOT NULL,
    pack_id TEXT NOT NULL,
    effective_from_date TEXT NOT NULL,
    effective_to_date TEXT NOT NULL DEFAULT '',
    effective_from_utc TEXT NOT NULL,
    effective_to_utc TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    assigned_by TEXT NOT NULL DEFAULT '',
    created_at_utc TEXT NOT NULL,
    FOREIGN KEY(participant_id) REFERENCES study_subjects(participant_id) ON DELETE CASCADE,
    FOREIGN KEY(pack_id) REFERENCES device_packs(pack_id)
);

CREATE INDEX IF NOT EXISTS idx_device_assignments_participant
ON device_assignments(participant_id, effective_from_utc);

CREATE INDEX IF NOT EXISTS idx_device_assignments_pack
ON device_assignments(pack_id, effective_from_utc);

CREATE TABLE IF NOT EXISTS maintenance_status (
    job TEXT PRIMARY KEY,
    last_attempt_utc TEXT NOT NULL,
    last_success_utc TEXT,
    duration_ms INTEGER NOT NULL,
    error TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS incidents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_uid TEXT NOT NULL UNIQUE,
    participant_id TEXT NOT NULL DEFAULT '',
    date_local TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    incident_type TEXT NOT NULL DEFAULT '',
    severity TEXT NOT NULL DEFAULT 'normal',
    status TEXT NOT NULL DEFAULT 'open',
    assigned_ra TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at_utc TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_incidents_status ON incidents(status, participant_id);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    occurred_at_utc TEXT NOT NULL,
    operator_username TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL,
    entity_type TEXT NOT NULL DEFAULT '',
    entity_id TEXT NOT NULL DEFAULT '',
    detail_json TEXT NOT NULL DEFAULT '{}'
);
"""

PORTAL_COLUMNS = {
    "portal_token_id": "TEXT NOT NULL DEFAULT ''",
    "portal_token_salt": "TEXT NOT NULL DEFAULT ''",
    "portal_token_hash": "TEXT NOT NULL DEFAULT ''",
    "portal_token_ciphertext": "TEXT NOT NULL DEFAULT ''",
    "portal_token_created_at_utc": "TEXT NOT NULL DEFAULT ''",
}

PARTICIPANT_COLUMNS = {
    "secret_ciphertext": "TEXT NOT NULL DEFAULT ''",
}

SUBJECT_COLUMNS = {
    "formal_started_at_utc": "TEXT NOT NULL DEFAULT ''",
    "withdrawn_at_utc": "TEXT NOT NULL DEFAULT ''",
    "withdrawn_by": "TEXT NOT NULL DEFAULT ''",
    "withdrawal_note": "TEXT NOT NULL DEFAULT ''",
    "s1_confirmed_at_utc": "TEXT NOT NULL DEFAULT ''",
    "s1_confirmed_by": "TEXT NOT NULL DEFAULT ''",
    "exposure_ended_at_utc": "TEXT NOT NULL DEFAULT ''",
    **PORTAL_COLUMNS,
    "awaiting_final_morning": "INTEGER NOT NULL DEFAULT 0",
    "close_notes": "TEXT NOT NULL DEFAULT ''",
    "preparation_started_at_utc": "TEXT NOT NULL DEFAULT ''",
    "ready_at_utc": "TEXT NOT NULL DEFAULT ''",
    "delivery_method": "TEXT NOT NULL DEFAULT ''",
    "logistics_status": "TEXT NOT NULL DEFAULT ''",
    "tracking_number": "TEXT NOT NULL DEFAULT ''",
}

LIGHTING_COLUMNS = {
    "prepared_at_utc": "TEXT NOT NULL DEFAULT ''",
    "verified_at_utc": "TEXT NOT NULL DEFAULT ''",
    "storage_backend": "TEXT NOT NULL DEFAULT 'local'",
    "object_key": "TEXT NOT NULL DEFAULT ''",
    "upload_status": "TEXT NOT NULL DEFAULT 'qc'",
    "is_test": "INTEGER NOT NULL DEFAULT 0",
    "record_start": "TEXT NOT NULL DEFAULT ''",
    "record_end": "TEXT NOT NULL DEFAULT ''",
    "coverage_minutes": "REAL",
}

QUESTIONNAIRE_COLUMNS = {
    "client_submitted_at_utc": "TEXT NOT NULL DEFAULT ''",
    "calendar_date_local": "TEXT NOT NULL DEFAULT ''",
    "alertness_at_utc": "TEXT NOT NULL DEFAULT ''",
    "moment_status": "TEXT NOT NULL DEFAULT ''",
}


def connect() -> sqlite3.Connection:
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(settings.db_path, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=FULL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


@contextmanager
def db():
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _ensure_subject_columns(conn: sqlite3.Connection) -> None:
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(study_subjects)")}
    if "batch_id" in existing:
        # The old revision trigger references both OLD.batch_id and NEW.batch_id.
        # Drop it atomically with the column. _ensure_field_operations recreates it.
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        conn.execute("DROP TRIGGER IF EXISTS bump_study_subjects_revision")
        conn.execute("ALTER TABLE study_subjects DROP COLUMN batch_id")
    for name, declaration in SUBJECT_COLUMNS.items():
        if name not in existing:
            conn.execute(f"ALTER TABLE study_subjects ADD COLUMN {name} {declaration}")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_subject_portal_token_id "
        "ON study_subjects(portal_token_id) WHERE portal_token_id <> ''"
    )
    duplicates = conn.execute(
        """SELECT candidate_uid,GROUP_CONCAT(participant_id, ', ') participant_ids
           FROM (SELECT candidate_uid,participant_id FROM study_subjects
                 WHERE candidate_uid IS NOT NULL AND candidate_uid<>''
                 ORDER BY participant_id)
           GROUP BY candidate_uid HAVING COUNT(*)>1"""
    ).fetchall()
    if duplicates:
        conflicts = "; ".join(f"{row['candidate_uid']} -> {row['participant_ids']}" for row in duplicates)
        logging.getLogger(__name__).warning(
            "同一候选人已绑定多个被试 ID：%s。保留现有记录，请对照候选池与原始记录人工核对；"
            "系统不会自动合并或删除，已阻止新增重复绑定。", conflicts,
        )
        # Preserve legacy duplicates without taking acquisition offline. These
        # guards only reject new conflicts, so existing studies remain editable.
        conn.execute(
            """CREATE TRIGGER IF NOT EXISTS prevent_duplicate_subject_candidate_insert
               BEFORE INSERT ON study_subjects
               WHEN NEW.candidate_uid IS NOT NULL AND NEW.candidate_uid<>''
                 AND EXISTS(SELECT 1 FROM study_subjects WHERE candidate_uid=NEW.candidate_uid)
               BEGIN SELECT RAISE(ABORT, 'candidate already assigned to a study subject'); END"""
        )
        conn.execute(
            """CREATE TRIGGER IF NOT EXISTS prevent_duplicate_subject_candidate_update
               BEFORE UPDATE OF candidate_uid ON study_subjects
               WHEN NEW.candidate_uid IS NOT OLD.candidate_uid
                 AND NEW.candidate_uid IS NOT NULL AND NEW.candidate_uid<>''
                 AND EXISTS(SELECT 1 FROM study_subjects WHERE candidate_uid=NEW.candidate_uid)
               BEGIN SELECT RAISE(ABORT, 'candidate already assigned to a study subject'); END"""
        )
    else:
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_subject_candidate_uid "
            "ON study_subjects(candidate_uid) WHERE candidate_uid IS NOT NULL AND candidate_uid<>''"
        )
        conn.execute("DROP TRIGGER IF EXISTS prevent_duplicate_subject_candidate_insert")
        conn.execute("DROP TRIGGER IF EXISTS prevent_duplicate_subject_candidate_update")


def _ensure_participant_columns(conn: sqlite3.Connection) -> None:
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(participants)")}
    for name, declaration in PARTICIPANT_COLUMNS.items():
        if name not in existing:
            conn.execute(f"ALTER TABLE participants ADD COLUMN {name} {declaration}")


def _ensure_lighting_columns(conn: sqlite3.Connection) -> None:
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(lighting_files)")}
    for name, declaration in LIGHTING_COLUMNS.items():
        if name not in existing:
            conn.execute(f"ALTER TABLE lighting_files ADD COLUMN {name} {declaration}")
    conn.execute("UPDATE lighting_files SET object_key=stored_path WHERE object_key='' AND stored_path<>''")


def _ensure_diary_columns(conn: sqlite3.Connection) -> None:
    # Leave v1 rows unchanged. Their explicit outdoor declarations are interpreted on read.
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(activity_diaries)")}
    for name in ("outdoor_status", "vehicle_status"):
        if name not in existing:
            conn.execute(f"ALTER TABLE activity_diaries ADD COLUMN {name} TEXT")


def _ensure_questionnaire_columns(conn: sqlite3.Connection) -> None:
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(questionnaire_responses)")}
    for name, declaration in QUESTIONNAIRE_COLUMNS.items():
        if name not in existing:
            conn.execute(f"ALTER TABLE questionnaire_responses ADD COLUMN {name} {declaration}")
    conn.execute("UPDATE questionnaire_responses SET calendar_date_local=date_local WHERE calendar_date_local=''")
    # Only the pre-calendar schema used the morning submission date as its key.
    # Modern records cannot be identified as legacy merely by equal dates.
    if "calendar_date_local" not in existing:
        _normalize_questionnaire_exposure_dates(conn)


def _normalize_questionnaire_exposure_dates(conn: sqlite3.Connection) -> None:
    legacy_rows = conn.execute(
        """SELECT id,participant_id,date(date_local,'-1 day') exposure_day
           FROM questionnaire_responses
           WHERE form_key='morning' AND calendar_date_local=date_local
           ORDER BY date_local,id"""
    ).fetchall()
    for row in legacy_rows:
        if not conn.execute(
            "SELECT 1 FROM questionnaire_responses WHERE participant_id=? AND date_local=? AND form_key='morning' AND id<>?",
            (row["participant_id"], row["exposure_day"], row["id"]),
        ).fetchone():
            conn.execute(
                """UPDATE questionnaire_responses SET date_local=?,
                   study_day=COALESCE((SELECT CAST(julianday(?)-julianday(start_date) AS INTEGER)+1
                     FROM study_subjects WHERE participant_id=questionnaire_responses.participant_id),study_day)
                   WHERE id=?""",
                (row["exposure_day"], row["exposure_day"], row["id"]),
            )


def _normalize_incident_statuses(conn: sqlite3.Connection) -> None:
    conn.execute("UPDATE incidents SET status='open' WHERE status='handling'")
    conn.execute("UPDATE incidents SET status='closed' WHERE status='resolved'")


def _normalize_subject_statuses(conn: sqlite3.Connection) -> None:
    conn.execute("UPDATE study_subjects SET status='completed' WHERE status IN ('closed','finished')")


def _normalize_device_statuses(conn: sqlite3.Connection) -> None:
    conn.execute("UPDATE device_packs SET status='in_use' WHERE status='running'")


def _ensure_acquisition_columns(conn: sqlite3.Connection) -> None:
    if "is_teaching" not in {r["name"] for r in conn.execute("PRAGMA table_info(gps_locations)")}:
        conn.execute("ALTER TABLE gps_locations ADD COLUMN is_teaching INTEGER NOT NULL DEFAULT 0")
    if "ingest_issue" not in {r["name"] for r in conn.execute("PRAGMA table_info(raw_events)")}:
        conn.execute("ALTER TABLE raw_events ADD COLUMN ingest_issue TEXT NOT NULL DEFAULT ''")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_raw_events_pending_archive ON raw_events(id) WHERE archive_ok=0")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_raw_events_issue ON raw_events(ingest_issue) WHERE ingest_issue<>''")
    columns = {r["name"] for r in conn.execute("PRAGMA table_info(device_assignments)")}
    for column in ("light_serial", "ax3_serial"):
        # NULL distinguishes unknown historical hardware from an explicitly empty serial.
        if column not in columns:
            conn.execute(f"ALTER TABLE device_assignments ADD COLUMN {column} TEXT")
    for key in ("participant_id", "pack_id"):
        index = f"idx_open_assignment_{key}"
        try:
            conn.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS {index} ON device_assignments({key}) WHERE effective_to_utc=''")
        except sqlite3.IntegrityError:
            logging.warning("设备分配存在历史冲突，保留记录并限制新增冲突，请核对 %s", key)
            for action in ("INSERT", "UPDATE"):
                ignore_current = "AND id <> OLD.id" if action == "UPDATE" else ""
                conn.execute(f"""CREATE TRIGGER IF NOT EXISTS guard_{index}_{action}
                    BEFORE {action} ON device_assignments WHEN NEW.effective_to_utc=''
                    AND EXISTS(SELECT 1 FROM device_assignments WHERE {key}=NEW.{key}
                        AND effective_to_utc='' {ignore_current})
                    BEGIN SELECT RAISE(ABORT,'duplicate open assignment'); END""")
        else:
            for action in ("INSERT", "UPDATE"):
                conn.execute(f"DROP TRIGGER IF EXISTS guard_{index}_{action}")


def check_revision(record, changes: dict, key: str = "expected_revision") -> None:
    """Compare a form's snapshot under the writer lock. Legacy callers may omit it."""
    if key not in changes:
        return
    revision = changes[key]
    if not record or type(revision) is not int or record["revision"] != revision:
        raise ValueError("记录已变更，请刷新后核对最新信息再操作")


def _ensure_field_operations(conn: sqlite3.Connection) -> None:
    if "hold_contact" not in {r["name"] for r in conn.execute("PRAGMA table_info(incidents)")}:
        conn.execute("ALTER TABLE incidents ADD COLUMN hold_contact INTEGER NOT NULL DEFAULT 0")
    # QC runs and GPS heartbeats must not invalidate an operator's open form.
    for table, key, fields in (
        ("study_subjects", "participant_id",
         "status assigned_ra notes expected_start expected_end start_date end_date final_end "
         "awaiting_final_morning pack_id preparation_started_at_utc logistics_status"),
        ("device_packs", "pack_id", "status current_participant_id light_serial ax3_serial notes"),
    ):
        if "revision" not in {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN revision INTEGER NOT NULL DEFAULT 0")
        changed = " OR ".join(f"OLD.{name} IS NOT NEW.{name}" for name in fields.split())
        conn.execute(f"""CREATE TRIGGER IF NOT EXISTS bump_{table}_revision
            AFTER UPDATE OF {','.join(fields.split())} ON {table}
            WHEN {changed}
            BEGIN
                UPDATE {table} SET revision=revision+1 WHERE {key}=NEW.{key};
            END""")


def init_db() -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.raw_archive_dir.mkdir(parents=True, exist_ok=True)
    if settings.light_storage_backend == "local":
        settings.raw_light_dir.mkdir(parents=True, exist_ok=True)
    conn = connect()
    try:
        conn.executescript(SCHEMA)
        install_gps_coverage_schema(conn)
        _ensure_participant_columns(conn)
        _ensure_acquisition_columns(conn)
        _ensure_subject_columns(conn)
        _ensure_lighting_columns(conn)
        _ensure_questionnaire_columns(conn)
        _ensure_diary_columns(conn)
        _ensure_field_operations(conn)
        from app.modules.device import checks
        from app.modules.acquisition_qc import upgrade
        from app.modules.admin import followups, recruitment
        checks.migrate(conn)
        upgrade.migrate(conn)
        followups.migrate(conn)
        recruitment.migrate(conn)
        _normalize_incident_statuses(conn)
        _normalize_subject_statuses(conn)
        _normalize_device_statuses(conn)
        conn.commit()
    finally:
        conn.close()
