"""Execute a plan, and unlock passphrase datasets."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from midstate.model import CommandSecret, Desired, EnvSecret
from midstate.plan import Create, Plan, Update
from midstate.ports import Middleware, MiddlewareError, SecretSource

CREATE = {
    "dataset": "pool.dataset.create",
    "smb_share": "sharing.smb.create",
    "snapshot_task": "pool.snapshottask.create",
    "scrub_task": "pool.scrub.create",
}
UPDATE = {
    "dataset": "pool.dataset.update",
    "smb_share": "sharing.smb.update",
    "snapshot_task": "pool.snapshottask.update",
    "scrub_task": "pool.scrub.update",
}


class ApplyRefused(Exception):
    """The plan has problems. Nothing was changed."""


def _resolve(value: Any, secrets: SecretSource) -> Any:
    """Replace each secret reference in a payload with its value."""
    if isinstance(value, (CommandSecret, EnvSecret)):
        return secrets.get(value)
    if isinstance(value, dict):
        return {k: _resolve(v, secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve(v, secrets) for v in value]
    return value


def apply_plan(
    plan: Plan, mw: Middleware, secrets: SecretSource, log: Callable[[str], None]
) -> int:
    """Make the creates and updates of plan, in order. Return how many were made."""
    if plan.has_problems:
        raise ApplyRefused("the plan has problems; nothing was changed")
    todo = [c for c in plan.changes if isinstance(c, (Create, Update))]
    done = 0
    for change in todo:
        try:
            if isinstance(change, Create):
                payload = _resolve(change.payload, secrets)
                if change.kind == "owner":
                    # chown keeps the ACL; setperm fails on the NFSv4 ACL of an SMB dataset.
                    mw.job("filesystem.chown", payload)
                else:
                    mw.call(CREATE[change.kind], payload)
                log(f"+ {change.kind} {change.name}")
            else:
                mw.call(UPDATE[change.kind], change.id, change.payload)
                log(f"~ {change.kind} {change.name}")
        except Exception:
            log(f"stopped after {done} of {len(todo)} changes, at {change.kind} {change.name}")
            raise
        done += 1
    return done


def unlock(dataset: str, desired: Desired, mw: Middleware, secrets: SecretSource) -> list[str]:
    """Unlock a passphrase dataset and its children. Return the names now unlocked."""
    wanted = {d.name: d for d in desired.datasets}
    if dataset not in wanted:
        raise ValueError(f"{dataset} is not a listed dataset")
    encryption = wanted[dataset].encryption
    if encryption is None:
        raise ValueError(f"{dataset} has no passphrase in the files; unlock its encryption root")
    options = {
        "datasets": [{"name": dataset, "passphrase": secrets.get(encryption.passphrase)}],
        "recursive": True,
    }
    result = mw.job("pool.dataset.unlock", dataset, options)
    failed = result.get("failed") or {}
    if dataset in failed:
        reason = failed[dataset].get("error", "unknown error")
        raise MiddlewareError("pool.dataset.unlock", f"{dataset}: {reason}")
    return sorted(result.get("unlocked") or [])
