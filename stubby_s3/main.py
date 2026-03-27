from __future__ import annotations

import argparse
import secrets
import string
from pathlib import Path

import uvicorn

from .app import create_app
from .config import AUTH_MODES, Config
from .db import Database


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="stubby-s3")
    subparsers = parser.add_subparsers(dest="command", required=True)

    serve = subparsers.add_parser("serve", help="Run the S3-compatible API server")
    add_config_args(serve)

    create_key = subparsers.add_parser("create-access-key", help="Create a new access key")
    add_config_args(create_key, include_bind=False)
    create_key.add_argument("--access-key-id", help="Explicit access key id")
    create_key.add_argument("--secret-key", help="Explicit secret access key")
    create_key.add_argument("--disabled", action="store_true", help="Create the key disabled")

    list_keys = subparsers.add_parser("list-access-keys", help="List configured access keys")
    add_config_args(list_keys, include_bind=False)

    return parser


def add_config_args(parser: argparse.ArgumentParser, *, include_bind: bool = True) -> None:
    parser.add_argument("--data-dir", default=None, help="State directory for SQLite and object files")
    parser.add_argument("--region", default=None, help="AWS region for SigV4 validation")
    parser.add_argument(
        "--auth-mode",
        default=None,
        choices=AUTH_MODES,
        help="Authentication mode: required, optional, or disabled",
    )
    parser.add_argument(
        "--max-clock-skew-seconds",
        type=int,
        default=None,
        help="Allowed SigV4 request timestamp skew in seconds",
    )
    if include_bind:
        parser.add_argument("--host", default=None, help="Bind address")
        parser.add_argument("--port", type=int, default=None, help="Bind port")


def resolve_config(args: argparse.Namespace) -> Config:
    return Config.from_env(
        data_dir=args.data_dir,
        bind_host=getattr(args, "host", None),
        bind_port=getattr(args, "port", None),
        region=args.region,
        max_clock_skew_seconds=args.max_clock_skew_seconds,
        auth_mode=args.auth_mode,
    )


def ensure_database(config: Config) -> Database:
    config.ensure_dirs()
    db = Database(config.db_path)
    db.init()
    return db


def generate_access_key_id() -> str:
    alphabet = string.ascii_uppercase + string.digits
    return "STUB" + "".join(secrets.choice(alphabet) for _ in range(16))


def generate_secret_key() -> str:
    alphabet = string.ascii_letters + string.digits + "/+="
    return "".join(secrets.choice(alphabet) for _ in range(40))


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    config = resolve_config(args)
    db = ensure_database(config)

    if args.command == "serve":
        uvicorn.run(create_app(config), host=config.bind_host, port=config.bind_port, log_level="info")
        return 0

    if args.command == "create-access-key":
        access_key_id = args.access_key_id or generate_access_key_id()
        secret_key = args.secret_key or generate_secret_key()
        record = db.create_access_key(access_key_id, secret_key, enabled=not args.disabled)
        print(f"access_key_id={record.access_key_id}")
        print(f"secret_key={record.secret_key}")
        print(f"enabled={str(record.enabled).lower()}")
        return 0

    if args.command == "list-access-keys":
        for record in db.list_access_keys():
            print(f"{record.access_key_id}\tenabled={int(record.enabled)}\tcreated_at={record.created_at}")
        return 0

    raise SystemExit(2)


if __name__ == "__main__":
    raise SystemExit(main())
