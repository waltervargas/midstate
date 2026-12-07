"""Compare the desired state with the NAS. Reads only: no write call, no secret."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from midstate.model import Dataset, Desired, ScrubTask, SmbShare, SnapshotTask
from midstate.ports import Middleware, MiddlewareError


def naming_schema(task: SnapshotTask) -> str:
    """One schema per schedule: TrueNAS keeps retention per schema, so two tasks on one
    dataset must not share it."""
    return f"auto-{task.schedule}-%Y-%m-%d_%H-%M"


SCHEDULE_FIELDS = ("minute", "hour", "dom", "month", "dow")


@dataclass(frozen=True)
class Create:
    kind: str
    name: str
    payload: dict[str, Any] = field(compare=False)


@dataclass(frozen=True)
class Update:
    kind: str
    name: str
    id: str | int
    fields: dict[str, tuple[object, object]]
    payload: dict[str, Any] = field(compare=False)


@dataclass(frozen=True)
class Problem:
    kind: str
    name: str
    message: str


@dataclass(frozen=True)
class NotManaged:
    kind: str
    name: str


Change = Create | Update | Problem | NotManaged


@dataclass
class Plan:
    changes: list[Change]

    @property
    def has_problems(self) -> bool:
        return any(isinstance(c, Problem) for c in self.changes)

    @property
    def has_changes(self) -> bool:
        return any(isinstance(c, (Create, Update)) for c in self.changes)

    def exit_code(self) -> int:
        if self.has_problems:
            return 1
        return 2 if self.has_changes else 0


def human_size(size: int) -> str:
    """The size as TrueNAS writes it, for example 1M or 128K."""
    for unit, factor in (("P", 2**50), ("T", 2**40), ("G", 2**30), ("M", 2**20), ("K", 2**10)):
        if size >= factor and size % factor == 0:
            return f"{size // factor}{unit}"
    return str(size)


def _parsed(ds: dict[str, Any], prop: str) -> Any:
    value = ds.get(prop)
    return value.get("parsed") if isinstance(value, dict) else value


def _atime(parsed: Any) -> bool | None:
    if isinstance(parsed, str):
        return parsed.lower() == "on"
    return parsed if parsed is None else bool(parsed)


# --- datasets ------------------------------------------------------------------------------


def _dataset_props(d: Dataset) -> dict[str, tuple[Any, Any]]:
    """Field name -> (desired value for comparison, value for the API payload)."""
    props: dict[str, tuple[Any, Any]] = {}
    if d.recordsize is not None:
        props["recordsize"] = (d.recordsize, human_size(d.recordsize))
    if d.compression is not None:
        props["compression"] = (d.compression, d.compression.upper())
    if d.quota is not None:
        props["quota"] = (d.quota, d.quota)
    if d.atime is not None:
        props["atime"] = (d.atime, "ON" if d.atime else "OFF")
    if d.copies is not None:
        props["copies"] = (d.copies, d.copies)
    return props


def _actual(ds: dict[str, Any], prop: str) -> Any:
    value = _parsed(ds, prop)
    if prop == "atime":
        return _atime(value)
    if prop == "copies" and value is not None:
        return int(value)
    if prop == "compression" and isinstance(value, str):
        return value.lower()
    return value


def _create_dataset(d: Dataset) -> Create:
    payload: dict[str, Any] = {"name": d.name, "type": "FILESYSTEM"}
    if d.share_type is not None:
        payload["share_type"] = d.share_type
    payload.update({k: api for k, (_, api) in _dataset_props(d).items()})
    if d.encryption is not None:
        payload["encryption"] = True
        payload["inherit_encryption"] = False
        payload["encryption_options"] = {"passphrase": d.encryption.passphrase}
    return Create("dataset", d.name, payload)


def _immutable(d: Dataset, ds: dict[str, Any]) -> list[str]:
    errors = []
    if d.share_type is not None and (ds.get("share_type") or "GENERIC") != d.share_type:
        errors.append(f"share_type is {ds.get('share_type') or 'GENERIC'}, not {d.share_type}")
    if d.share_type == "SMB" and _parsed(ds, "casesensitivity") != "insensitive":
        errors.append("casesensitivity is not insensitive, as SMB needs")
    if d.encryption is not None and ds.get("encryption_root") != d.name:
        errors.append("encryption: the dataset is not its own encryption root with a passphrase")
    return [f"cannot change after creation: {e}" for e in errors]


def _nearest(name: str, actual: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    """The dataset name, or its nearest ancestor that is on the NAS."""
    while name:
        if name in actual:
            return actual[name]
        name = name.rpartition("/")[0]
    return None


def _plan_datasets(desired: Desired, mw: Middleware) -> tuple[list[Change], set[str]]:
    """Return the changes and the names of datasets that are locked or will not exist."""
    pools = {p["name"] for p in mw.call("pool.query", [])}
    rows = mw.call("pool.dataset.query", [], {"extra": {"retrieve_children": False}})
    actual = {ds["id"]: ds for ds in rows}
    wanted = sorted(desired.datasets, key=lambda d: (d.name.count("/"), d.name))
    wanted_names = {d.name for d in wanted}
    changes: list[Change] = []
    unusable: set[str] = set()
    locked_roots: set[str] = set()

    for d in wanted:
        parent = d.name.rsplit("/", 1)[0]
        ds = actual.get(d.name)
        if d.pool not in pools:
            changes.append(Problem("dataset", d.name, f"pool {d.pool} does not exist"))
            unusable.add(d.name)
            continue
        if parent in unusable:
            unusable.add(d.name)
            continue
        if ds is None:
            ancestor = _nearest(parent, actual)
            if ancestor is not None and ancestor.get("locked"):
                root = ancestor.get("encryption_root") or ancestor["id"]
                if root not in locked_roots:
                    locked_roots.add(root)
                    changes.append(Problem("dataset", root, f"locked: run midstate unlock {root}"))
                unusable.add(d.name)
                continue
            if parent not in actual and parent not in wanted_names:
                changes.append(
                    Problem("dataset", d.name, f"parent {parent} is not on the NAS and not listed")
                )
                unusable.add(d.name)
                continue
            changes.append(_create_dataset(d))
            continue
        if ds.get("locked"):
            root = ds.get("encryption_root") or d.name
            if root not in locked_roots:
                locked_roots.add(root)
                changes.append(Problem("dataset", root, f"locked: run midstate unlock {root}"))
            unusable.add(d.name)
            continue
        immutable = _immutable(d, ds)
        if immutable:
            changes += [Problem("dataset", d.name, m) for m in immutable]
            continue
        diff = {
            k: (_actual(ds, k), want)
            for k, (want, _) in _dataset_props(d).items()
            if _actual(ds, k) != want
        }
        if diff:
            payload = {k: _dataset_props(d)[k][1] for k in diff}
            changes.append(Update("dataset", d.name, d.name, diff, payload))

    managed_pools = {d.pool for d in wanted}
    for name in sorted(actual):
        if "/" in name and name.split("/")[0] in managed_pools and name not in wanted_names:
            changes.append(NotManaged("dataset", name))
    return changes, unusable


def _plan_owners(
    desired: Desired, mw: Middleware, unusable: set[str], creates: set[str]
) -> list[Change]:
    changes: list[Change] = []
    for d in sorted(desired.datasets, key=lambda d: (d.name.count("/"), d.name)):
        if d.owner is None or d.name in unusable:
            continue
        path = f"/mnt/{d.name}"
        payload = {"path": path, "user": d.owner.user, "group": d.owner.group, "options": {}}
        if d.name in creates:
            changes.append(Create("owner", d.name, payload))
            continue
        try:
            stat = mw.call("filesystem.stat", path)
        except MiddlewareError as err:
            changes.append(
                Problem("owner", d.name, f"cannot read the owner of {path}: {err.message}")
            )
            continue
        if (stat.get("user"), stat.get("group")) != (d.owner.user, d.owner.group):
            changes.append(Create("owner", d.name, payload))
    return changes


# --- users ---------------------------------------------------------------------------------


def _plan_users(desired: Desired, mw: Middleware) -> list[Change]:
    changes: list[Change] = []
    for user in desired.users:
        rows = mw.call("user.query", [["username", "=", user.username]])
        if not rows:
            changes.append(
                Problem(
                    "user", user.username, "make the user by hand (midstate does not create users)"
                )
            )
        elif user.smb and not rows[0].get("smb"):
            changes.append(Problem("user", user.username, "turn on SMB for the user by hand"))
    return changes


# --- SMB shares ----------------------------------------------------------------------------


def _share_payload(s: SmbShare) -> dict[str, Any]:
    payload: dict[str, Any] = {"name": s.name, "path": f"/mnt/{s.path}", "purpose": s.purpose}
    if s.timemachine_quota is not None:
        payload["options"] = {"purpose": s.purpose, "timemachine_quota": s.timemachine_quota}
    return payload


def _plan_shares(desired: Desired, mw: Middleware) -> list[Change]:
    actual = {s["name"]: s for s in mw.call("sharing.smb.query", [])}
    changes: list[Change] = []
    for s in desired.smb_shares:
        want = _share_payload(s)
        have = actual.get(s.name)
        if have is None:
            changes.append(Create("smb_share", s.name, want))
            continue
        diff: dict[str, tuple[object, object]] = {}
        for key in ("path", "purpose"):
            if have.get(key) != want[key]:
                diff[key] = (have.get(key), want[key])
        if s.timemachine_quota is not None:
            old = (have.get("options") or {}).get("timemachine_quota")
            if old != s.timemachine_quota:
                diff["timemachine_quota"] = (old, s.timemachine_quota)
        if diff:
            payload = {k: v for k, v in want.items() if k in diff or k == "options"}
            changes.append(Update("smb_share", s.name, have["id"], diff, payload))
    for name in sorted(set(actual) - {s.name for s in desired.smb_shares}):
        changes.append(NotManaged("smb_share", name))
    return changes


# --- tasks ---------------------------------------------------------------------------------


def _snapshot_schedule(task: SnapshotTask) -> dict[str, str]:
    hour = "*" if task.schedule == "hourly" else "00"
    dow = "7" if task.schedule == "weekly" else "*"
    return {"minute": "00", "hour": hour, "dom": "*", "month": "*", "dow": dow}


def _snapshot_payload(task: SnapshotTask) -> dict[str, Any]:
    value, unit = task.lifetime()
    return {
        "dataset": task.dataset,
        "recursive": task.recursive,
        "lifetime_value": value,
        "lifetime_unit": unit,
        "naming_schema": naming_schema(task),
        "schedule": _snapshot_schedule(task),
        "enabled": True,
    }


def _schedule_diff(have: dict[str, Any], want: dict[str, str]) -> dict[str, tuple[object, object]]:
    return {
        f"schedule.{k}": (have.get(k), want[k])
        for k in SCHEDULE_FIELDS
        if str(have.get(k)) != want[k]
    }


def _plan_snapshots(desired: Desired, mw: Middleware, unusable: set[str]) -> list[Change]:
    actual = {(t["dataset"], t["naming_schema"]): t for t in mw.call("pool.snapshottask.query", [])}
    changes: list[Change] = []
    for task in desired.snapshot_tasks:
        if task.dataset in unusable:
            continue
        want = _snapshot_payload(task)
        have = actual.get((task.dataset, naming_schema(task)))
        if have is None:
            changes.append(Create("snapshot_task", task.dataset, want))
            continue
        diff = {
            k: (have.get(k), want[k])
            for k in ("recursive", "lifetime_value", "lifetime_unit")
            if have.get(k) != want[k]
        }
        diff.update(_schedule_diff(have.get("schedule", {}), want["schedule"]))
        if diff:
            changes.append(Update("snapshot_task", task.dataset, have["id"], diff, want))
    wanted = {(t.dataset, naming_schema(t)) for t in desired.snapshot_tasks}
    for dataset, schema in sorted(set(actual) - wanted):
        changes.append(NotManaged("snapshot_task", f"{dataset} ({schema})"))
    return changes


def _scrub_payload(task: ScrubTask, pool_id: int) -> dict[str, Any]:
    dow = "7" if task.every_days >= 7 else "*"
    return {
        "pool": pool_id,
        "threshold": task.every_days - 1,
        "schedule": {"minute": "00", "hour": "00", "dom": "*", "month": "*", "dow": dow},
        "enabled": True,
    }


def _plan_scrubs(desired: Desired, mw: Middleware) -> list[Change]:
    pools = {p["name"]: p["id"] for p in mw.call("pool.query", [])}
    actual = {t["pool_name"]: t for t in mw.call("pool.scrub.query", [])}
    changes: list[Change] = []
    for task in desired.scrub_tasks:
        if task.pool not in pools:
            changes.append(Problem("scrub_task", task.pool, f"pool {task.pool} does not exist"))
            continue
        want = _scrub_payload(task, pools[task.pool])
        have = actual.get(task.pool)
        if have is None:
            changes.append(Create("scrub_task", task.pool, want))
            continue
        diff: dict[str, tuple[object, object]] = {}
        if have.get("threshold") != want["threshold"]:
            diff["threshold"] = (have.get("threshold"), want["threshold"])
        diff.update(_schedule_diff(have.get("schedule", {}), want["schedule"]))
        if diff:
            changes.append(Update("scrub_task", task.pool, have["id"], diff, want))
    for name in sorted(set(actual) - {t.pool for t in desired.scrub_tasks}):
        changes.append(NotManaged("scrub_task", name))
    return changes


# --- the plan ------------------------------------------------------------------------------


def make_plan(desired: Desired, mw: Middleware) -> Plan:
    """Read the NAS and return the changes that make it match desired, in apply order."""
    datasets, unusable = _plan_datasets(desired, mw)
    creates = {c.name for c in datasets if isinstance(c, Create)}
    owners = _plan_owners(desired, mw, unusable, creates)
    changes = (
        datasets
        + owners
        + _plan_users(desired, mw)
        + _plan_shares(desired, mw)
        + _plan_snapshots(desired, mw, unusable)
        + _plan_scrubs(desired, mw)
    )
    return Plan(changes)
