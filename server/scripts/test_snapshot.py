from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parents[1]
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from app.core.state_bundle import create_state_bundle, inspect_state_bundle, restore_state_bundle  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.modules.light.storage import get_light_storage  # noqa: E402


def verify_objects(manifest: dict) -> dict:
    """Read confirmed raw objects from this environment, one temporary file at a time."""
    storage = None
    skipped = {"local": 0, "pending": 0, "uploaded": 0}
    failures = []
    verified = 0
    for item in manifest["lighting_canonical_objects"]:
        backend = item["storage_backend"]
        status = item.get("upload_status", "qc")
        if backend == "local":
            skipped["local"] += 1
            continue
        if backend == "oss" and status in ("pending", "uploaded", "abandoned"):
            skipped[status] = skipped.get(status, 0) + 1
            continue
        if backend != "oss" or status != "qc":
            reason = "unknown_backend_or_upload_status"
        elif (settings.light_storage_backend != "oss" or not settings.oss_bucket
              or item.get("bucket") != settings.oss_bucket):
            reason = "oss_bucket_mismatch"
        else:
            try:
                if storage is None:
                    storage = get_light_storage()
                path = storage.download_to_temp(item["object_key"])
                try:
                    if path.stat().st_size != item["size"]:
                        reason = "size_mismatch"
                    else:
                        with path.open("rb") as data:
                            digest = hashlib.file_digest(data, "sha256").hexdigest()
                        reason = "" if digest == item["sha256"].lower() else "sha256_mismatch"
                finally:
                    path.unlink(missing_ok=True)
            except Exception:
                # SDK exceptions can contain credentials and signed request details.
                reason = "unreadable"
        if reason:
            failures.append({"upload_uid": item["upload_uid"], "reason": reason})
        else:
            verified += 1
    return {"verified": verified, "skipped": skipped, "failed": len(failures), "failures": failures}


def main() -> None:
    parser = argparse.ArgumentParser(description="Export, inspect, or restore a LEHUE State Bundle")
    sub = parser.add_subparsers(dest="command", required=True)
    export = sub.add_parser("export")
    export.add_argument("destination", type=Path)
    inspect = sub.add_parser("inspect")
    inspect.add_argument("source", type=Path)
    inspect.add_argument("--verify-objects", action="store_true",
                         help="Download confirmed OSS Lighting objects and verify byte lengths and SHA-256")
    restore = sub.add_parser("restore")
    restore.add_argument("source", type=Path)
    restore.add_argument("--backup-dir", type=Path, default=settings.data_dir / "restore_backups")
    restore.add_argument("--api-stopped", action="store_true", help="Confirm the API and all writers have been stopped; prefer scripts/server_snapshot.sh")
    args = parser.parse_args()
    if args.command == "export":
        print(create_state_bundle(args.destination))
    elif args.command == "inspect":
        manifest = inspect_state_bundle(args.source)
        if args.verify_objects:
            manifest["object_verification"] = verify_objects(manifest)
        print(json.dumps(manifest, ensure_ascii=False, indent=2))
        if args.verify_objects and manifest["object_verification"]["failed"]:
            raise SystemExit(1)
    else:
        if not args.api_stopped:
            parser.error("Stop the API and all writers before restore; use scripts/server_snapshot.sh <test|prod> restore filename.zip")
        rollback, manifest = restore_state_bundle(args.source, args.backup_dir)
        print(json.dumps({
            "restored": str(args.source),
            "rollback_state_bundle": str(rollback) if rollback.is_file() else None,
            "preserved_unusable_state": str(rollback) if rollback.is_dir() else None,
            "source_environment": manifest["runtime_environment"],
            "credentials_reencrypted": True,
        }))


if __name__ == "__main__":
    main()
