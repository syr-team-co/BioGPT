"""Inventory legacy project data; optionally import an isolated HiRes snapshot."""

from __future__ import annotations

import argparse
import json

from backend.services.mapcore.migration import inventory, stage_import
from backend.services.mapcore.store import configured_store


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--project",
        required=True,
        help="Existing project root; read-only unless activating/rolling back",
    )
    parser.add_argument(
        "--stage", action="store_true", help="Explicitly write a staging SQL snapshot"
    )
    parser.add_argument(
        "--initialize", action="store_true", help="Create MapCore schema before staging"
    )
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--activate", action="store_true", help="Offline verified authority switch")
    modes.add_argument(
        "--rollback", action="store_true", help="Offline rollback before new SQL mutations"
    )
    parser.add_argument(
        "--offline-confirmed",
        action="store_true",
        help="All backend/runner writers have been stopped",
    )
    args = parser.parse_args()
    if args.initialize and not (args.stage or args.activate):
        parser.error("--initialize requires --stage or --activate")
    if args.activate or args.rollback:
        from backend.services.mapcore.cutover import activate, rollback

        store = configured_store()
        if args.initialize:
            store.initialize()
        result = (activate if args.activate else rollback)(
            store, args.project, offline_confirmed=args.offline_confirmed
        )
        print(json.dumps(result, indent=2))
        return
    snapshot = inventory(args.project)
    result = {
        key: value for key, value in snapshot.items() if key not in {"records", "source_files", "session_state"}
    }
    result["source_file_count"] = len(snapshot["source_files"])
    if args.stage:
        store = configured_store()
        if args.initialize:
            store.initialize()
        imported = stage_import(store, snapshot)
        result["import"] = {k: v for k, v in imported.items() if k != "source_files"}
    else:
        result["mode"] = "read-only inventory"
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
