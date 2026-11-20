"""Command implementations for ``python -m app``."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from app.config import Settings
from app.storage.paths import DataLayout


def _layout() -> DataLayout:
    layout = DataLayout(Settings().data_root)
    layout.ensure()
    return layout


def _db_init(_args: argparse.Namespace) -> int:
    from app.db.schema import ensure_database

    layout = _layout()
    print(f"database {layout.database_path} at revision {ensure_database(layout.database_path)}")
    return 0


def _db_status(_args: argparse.Namespace) -> int:
    from app.db.schema import current_revision, head_revision

    layout = _layout()
    if not layout.database_path.exists():
        print(f"database {layout.database_path} does not exist yet (head {head_revision()})")
        return 1
    found, head = current_revision(layout.database_path), head_revision()
    print(f"database {layout.database_path}: revision {found}, head {head}")
    return 0 if found == head else 1


def _db_backup(_args: argparse.Namespace) -> int:
    from app.db.backup import create_backup

    layout = _layout()
    report = create_backup(layout.database_path, layout.folder("backups"))
    print(json.dumps(asdict(report), indent=2))
    return 0


def _db_verify(args: argparse.Namespace) -> int:
    from app.db.backup import BackupVerificationError, verify_backup

    try:
        report = verify_backup(Path(args.path))
    except BackupVerificationError as exc:
        print(f"backup verification FAILED: {exc}", file=sys.stderr)
        return 1
    print(f"backup verified: {report.path} (revision {report.revision})")
    return 0


def _db_upgrade(_args: argparse.Namespace) -> int:
    from app.db.backup import create_backup
    from app.db.schema import current_revision, head_revision, upgrade_database

    layout = _layout()
    if current_revision(layout.database_path) == head_revision():
        print("database is already at head")
        return 0
    report = create_backup(layout.database_path, layout.folder("backups"))
    print(f"verified backup written: {report.path}")
    print(f"database upgraded to {upgrade_database(layout.database_path)}")
    return 0


def _serve(args: argparse.Namespace) -> int:
    import uvicorn

    from app.config import API_HOST

    settings = Settings()
    uvicorn.run(
        "app.main:create_app", factory=True, host=API_HOST, port=settings.api_port,
        workers=1, reload=False, log_level=args.log_level,
    )
    return 0


def _openapi(args: argparse.Namespace) -> int:
    from app.main import build_openapi

    Path(args.output).write_text(json.dumps(build_openapi(), indent=2) + "\n", encoding="utf-8")
    print(f"OpenAPI document written to {args.output}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app", description="GTA VI Media Studio backend")
    commands = parser.add_subparsers(dest="command", required=True)

    db = commands.add_parser("db", help="database maintenance").add_subparsers(dest="db_command", required=True)
    db.add_parser("init", help="create the database if missing, otherwise check it is at head").set_defaults(func=_db_init)
    db.add_parser("status", help="show the schema revision").set_defaults(func=_db_status)
    db.add_parser("backup", help="write a verified backup to DATA_ROOT\\backups").set_defaults(func=_db_backup)
    verify = db.add_parser("verify-backup", help="re-verify a backup against its manifest")
    verify.add_argument("path")
    verify.set_defaults(func=_db_verify)
    db.add_parser("upgrade", help="back up, verify, then migrate to head").set_defaults(func=_db_upgrade)

    serve = commands.add_parser("serve", help="run the API on 127.0.0.1")
    serve.add_argument("--log-level", default="info")
    serve.set_defaults(func=_serve)

    openapi = commands.add_parser("openapi", help="write the OpenAPI document")
    openapi.add_argument("--output", default="openapi.json")
    openapi.set_defaults(func=_openapi)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)
