from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from . import service as gps_service

KNOTS_TO_KMH = 1.852


def _number(payload: dict[str, Any], key: str, *, required: bool = False) -> float | None:
    raw = payload.get(key)
    if raw in (None, ""):
        if required:
            raise ValueError(f"Traccar field '{key}' is required.")
        return None
    try:
        return gps_service.finite_number(raw)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"Traccar field '{key}' must be numeric.") from exc


def _recorded_at(payload: dict[str, Any]) -> datetime:
    raw = _number(payload, "timestamp", required=True)
    assert raw is not None
    try:
        return datetime.fromtimestamp(raw, tz=timezone.utc)
    except (ValueError, OSError, OverflowError) as exc:
        raise ValueError("Traccar field 'timestamp' must be a valid Unix timestamp in seconds.") from exc


def _sanitized_payload(participant_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    clean = dict(payload)
    clean["id"] = participant_id
    clean["_credential_redacted"] = True
    return clean


def _event_uid(payload: dict[str, Any]) -> str:
    return gps_service.digest_uid("traccar", payload)


def _location(payload: dict[str, Any]) -> dict[str, Any]:
    lat = _number(payload, "lat", required=True)
    lon = _number(payload, "lon", required=True)
    assert lat is not None and lon is not None
    if not -90 <= lat <= 90:
        raise ValueError("Traccar latitude is outside [-90, 90].")
    if not -180 <= lon <= 180:
        raise ValueError("Traccar longitude is outside [-180, 180].")

    accuracy = _number(payload, "accuracy")
    altitude = _number(payload, "altitude")
    speed_knots = _number(payload, "speed")
    bearing = _number(payload, "bearing")
    battery = _number(payload, "batt")
    if accuracy is not None and accuracy < 0:
        raise ValueError("Traccar accuracy cannot be negative.")
    if speed_knots is not None and speed_knots < 0:
        raise ValueError("Traccar speed cannot be negative.")
    if battery is not None and not 0 <= battery <= 100:
        raise ValueError("Traccar battery percentage is outside [0, 100].")

    return {
        "lat": lat, "lon": lon, "acc": accuracy, "alt": altitude,
        "vel": gps_service.finite_number(speed_knots * KNOTS_TO_KMH) if speed_knots is not None else None,
        "cog": bearing, "batt": int(round(battery)) if battery is not None else None,
        "t": payload.get("alarm") or None, "source": "traccar",
    }


def ingest(
    participant_id: str,
    payload: dict[str, Any],
    received_override: datetime | None = None,
    *, auth_version: str | None = None,
) -> dict[str, Any]:
    received = received_override.astimezone(timezone.utc) if received_override else gps_service.utc_now()
    sanitized = _sanitized_payload(participant_id, payload)
    try:
        recorded = _recorded_at(payload)
    except ValueError:
        # Retain the device's timestamp verbatim, without guessing seconds or
        # milliseconds. Acknowledgement lets the next queued fix reach LEHUE.
        recorded = None
    return gps_service.persist_event(
        participant_id, sanitized, uid=_event_uid(sanitized), msg_type="location",
        headers_user=None, headers_device="traccar", received=received, recorded=recorded,
        location=_location(payload) if recorded is not None else None,
        issue="invalid_tst" if recorded is None else "", auth_version=auth_version,
    )
