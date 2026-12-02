import argparse
import asyncio
import sys

from cryptography.fernet import Fernet

from conveyor.core.config import ApiSettings
from conveyor.domain.keys import NameTakenError, issue_key, revoke_key
from conveyor.infra.db.session import make_engine, make_sessionmaker


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m conveyor.cli.keys")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="issue an API key and a webhook secret")
    create.add_argument("--name", required=True)
    create.add_argument("--rate", type=_positive_int, default=60, help="requests per minute")
    create.add_argument("--internal-webhook", action="store_true")
    revoke = commands.add_parser("revoke", help="revoke an API key by its prefix")
    revoke.add_argument("--prefix", required=True)
    return parser


async def _create(settings: ApiSettings, args: argparse.Namespace) -> int:
    fernet = Fernet(settings.webhook_secret_key.get_secret_value())
    engine = make_engine(settings)
    try:
        async with make_sessionmaker(engine)() as session:
            issued = await issue_key(session, fernet, args.name, args.rate, args.internal_webhook)
    except NameTakenError:
        print(f"error: name already taken: {args.name}", file=sys.stderr)
        return 1
    finally:
        await engine.dispose()
    print(f"key: {issued.key}")
    print(f"secret: {issued.secret}")
    print("Both are shown once. Store them now.")
    return 0


async def _revoke(settings: ApiSettings, args: argparse.Namespace) -> int:
    engine = make_engine(settings)
    try:
        async with make_sessionmaker(engine)() as session:
            revoked = await revoke_key(session, args.prefix)
    finally:
        await engine.dispose()
    if not revoked:
        print(f"error: no active key with prefix {args.prefix}", file=sys.stderr)
        return 1
    print(f"revoked: {args.prefix}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    command = _create if args.command == "create" else _revoke
    return asyncio.run(command(ApiSettings(), args))


if __name__ == "__main__":
    sys.exit(main())
