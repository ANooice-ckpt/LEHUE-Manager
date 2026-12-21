"""Contact holds are operational decisions. They never confer acquisition credit."""
from __future__ import annotations


def active_holds(conn) -> set[tuple[str, str]]:
    return {tuple(row) for row in conn.execute(
        "SELECT participant_id,date_local FROM incidents WHERE hold_contact=1 AND status='open'"
    )}


def can_remind(holds, participant_id, day="") -> bool:
    if not day:
        # An undated reminder can't distinguish which exposure day is intended.
        return not any(pid == participant_id for pid, _ in holds)
    return (participant_id, "") not in holds and (participant_id, day) not in holds
