"""Add advisory data only. Never reinterpret a historical close or re-read archived raw."""
from __future__ import annotations


def migrate(conn):
    for table, fields in (
        ("incidents", {"auto_resolved": "INTEGER NOT NULL DEFAULT 0"}),
        ("lighting_hourly_qc", {"median_interval_seconds": "REAL", "spectrum_bins": "INTEGER",
                                "longest_gap_seconds": "INTEGER"}),
    ):
        existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, decl in fields.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
