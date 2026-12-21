from datetime import datetime, timezone
import json

from .db import db


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def record_audit(conn, operator: str, action: str, entity_type: str = "", entity_id: str = "", detail: dict | None = None):
    """Use the caller's transaction so an operation and its evidence commit together."""
    conn.execute(
        "INSERT INTO audit_log(occurred_at_utc,operator_username,action,entity_type,entity_id,detail_json) VALUES(?,?,?,?,?,?)",
        (now_iso(), operator, action, entity_type, entity_id, json.dumps(detail or {}, ensure_ascii=False)),
    )


def audit(operator: str, action: str, entity_type: str = "", entity_id: str = "", detail: dict | None = None):
    with db() as conn:
        record_audit(conn, operator, action, entity_type, entity_id, detail)
