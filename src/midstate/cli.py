"""midstate plan | apply | unlock."""

from __future__ import annotations

import argparse
import os
import shlex
import sys
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from pathlib import Path

from midstate.adapters.secrets import ProcessSecretSource
from midstate.adapters.websocket import WebSocketMiddleware, make_ssl_context
from midstate.apply import ApplyRefused, apply_plan, unlock
from midstate.config import ConfigError, load_dir
from midstate.model import CommandSecret
from midstate.plan import Create, Update, make_plan
from midstate.ports import Middleware, MiddlewareError, SecretError
from midstate.render import render_plan


@dataclass(frozen=True)
class Connection:
    host: str
    api_key: str = field(repr=False)
    ca_file: Path | None = None


Connector = Callable[[Connection], AbstractContextManager[Middleware]]


def _connect(conn: Connection) -> AbstractContextManager[Middleware]:
    return WebSocketMiddleware(conn.host, conn.api_key, make_ssl_context(conn.ca_file))


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="midstate", description="Declarative state for TrueNAS SCALE: plan, apply, unlock."
    )
    p.add_argument(
        "--host", default=os.environ.get("MIDSTATE_HOST"), help="NAS host name (env MIDSTATE_HOST)"
    )
    p.add_argument(
        "--api-key-command",
        help="command that prints the API key, for example 'pass show nas/midstate' "
        "(else env MIDSTATE_API_KEY)",
    )
    p.add_argument(
        "--ca-file", type=Path, help="CA certificate file (default: the system trust store)"
    )
    sub = p.add_subparsers(dest="command", required=True)
    plan = sub.add_parser("plan", help="show the changes; exit 0 none, 2 changes, 1 problems")
    plan.add_argument("dir", type=Path)
    apply = sub.add_parser("apply", help="make the changes")
    apply.add_argument("dir", type=Path)
    apply.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    unl = sub.add_parser("unlock", help="unlock a passphrase dataset and its children")
    unl.add_argument("dir", type=Path)
    unl.add_argument("dataset")
    return p


def _connection(args: argparse.Namespace) -> Connection:
    if not args.host:
        raise SecretError("no host: use --host or MIDSTATE_HOST")
    if args.api_key_command:
        key = ProcessSecretSource().get(CommandSecret(command=shlex.split(args.api_key_command)))
    else:
        key = os.environ.get("MIDSTATE_API_KEY", "")
    if not key:
        raise SecretError("no API key: use --api-key-command or MIDSTATE_API_KEY")
    return Connection(args.host, key, args.ca_file)


def _confirm(count: int) -> bool:
    if not sys.stdin.isatty():
        raise ApplyRefused("refusing: no terminal; use --yes")
    return input(f"Apply these {count} changes? [y/N] ").strip().lower() in ("y", "yes")


def main(argv: list[str] | None = None, *, connect: Connector | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        desired = load_dir(args.dir)
        conn = _connection(args)
        with (connect or _connect)(conn) as mw:
            if args.command == "unlock":
                names = unlock(args.dataset, desired, mw, ProcessSecretSource())
                print("unlocked: " + ", ".join(names))
                return 0
            plan = make_plan(desired, mw)
            for line in render_plan(plan):
                print(line)
            if args.command == "plan":
                return plan.exit_code()
            if plan.has_problems:
                raise ApplyRefused("refusing: the plan has problems; nothing was changed")
            if not plan.has_changes:
                print("no changes")
                return 0
            count = sum(1 for c in plan.changes if isinstance(c, (Create, Update)))
            if not args.yes and not _confirm(count):
                print("nothing was changed")
                return 1
            made = apply_plan(plan, mw, ProcessSecretSource(), print)
            print(f"applied {made} changes")
            return 0
    except (ConfigError, MiddlewareError, SecretError, ApplyRefused, ValueError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
