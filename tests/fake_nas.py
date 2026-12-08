"""An in-memory TrueNAS for tests. It answers with the shapes that TrueNAS SCALE 25.10 returns
(read from a real NAS on 2026-12-07) and refuses every method midstate must never call."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any

from midstate.model import parse_size
from midstate.ports import MiddlewareError

FORBIDDEN = ("pool.create", "pool.export", "user.create")
READS = {
    "pool.query",
    "pool.dataset.query",
    "filesystem.stat",
    "user.query",
    "sharing.smb.query",
    "pool.snapshottask.query",
    "pool.scrub.query",
}


def _human(size: int) -> str:
    for unit, factor in (("T", 2**40), ("G", 2**30), ("M", 2**20), ("K", 2**10)):
        if size >= factor and size % factor == 0:
            return f"{size // factor}{unit}"
    return str(size)


def _prop(parsed: Any, value: Any, source: str = "LOCAL") -> dict[str, Any]:
    raw = (
        "0" if parsed is None else str(parsed).lower() if isinstance(parsed, bool) else str(parsed)
    )
    return {
        "parsed": parsed,
        "rawvalue": raw,
        "value": value,
        "source": source,
        "source_info": None,
    }


@dataclass
class _Ds:
    name: str
    recordsize: int = 131072
    compression: str = "lz4"
    quota: int | None = None
    atime: bool = True
    copies: int = 1
    casesensitivity: str = "sensitive"
    share_type: str | None = None
    passphrase: str | None = None  # set only on an encryption root
    locked: bool = False
    owner: tuple[str, str] = ("root", "root")
    acl: bool = False  # SMB datasets get an NFSv4 ACL


def _match(item: dict[str, Any], filters: list[list[Any]]) -> bool:
    for name, op, value in filters:
        if op != "=":
            raise MiddlewareError("query", f"fake supports only '=', not {op!r}")
        if item.get(name) != value:
            return False
    return True


@dataclass
class FakeNas:
    pools: list[str]
    users: list[str] = field(default_factory=list)
    smb_users: bool = True
    fail_on_write: int | None = None
    calls: list[tuple[str, tuple[Any, ...]]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._ds: dict[str, _Ds] = {p: _Ds(p) for p in self.pools}
        self._shares: list[dict[str, Any]] = []
        self._snaps: list[dict[str, Any]] = []
        # pool.create makes a scrub task for each pool: every 35 days, Sunday 00:00.
        self._scrubs: list[dict[str, Any]] = [
            {
                "id": i + 1,
                "pool": i + 1,
                "pool_name": p,
                "threshold": 35,
                "description": "",
                "enabled": True,
                "schedule": {"minute": "00", "hour": "00", "dom": "*", "month": "*", "dow": "7"},
            }
            for i, p in enumerate(self.pools)
        ]
        self._writes = 0
        self._next_id = 100

    # --- helpers for tests -------------------------------------------------------------
    def lock(self, name: str) -> None:
        self._ds[name].locked = True
        for child in self._ds.values():
            if child.name.startswith(name + "/") and self._root(child.name) == name:
                child.locked = True

    def write_calls(self) -> list[str]:
        return [m for m, _ in self.calls if m not in READS]

    # --- the Middleware port -----------------------------------------------------------
    def call(self, method: str, *params: Any) -> Any:
        self.calls.append((method, copy.deepcopy(params)))
        assert method not in FORBIDDEN and not method.endswith(".delete"), f"forbidden: {method}"
        handler = getattr(self, "_" + method.replace(".", "_"), None)
        if handler is None:
            raise MiddlewareError(method, "method not found")
        if method not in READS:
            self._writes += 1
            if self.fail_on_write == self._writes:
                raise MiddlewareError(method, "injected failure")
        return handler(*params)

    def job(self, method: str, *params: Any) -> Any:
        jobs = ("filesystem.setperm", "filesystem.chown", "pool.dataset.unlock")
        assert method in jobs, f"not a job: {method}"
        return self.call(method, *params)

    # --- encryption --------------------------------------------------------------------
    def _root(self, name: str) -> str | None:
        parts = name.split("/")
        for i in range(len(parts), 0, -1):
            candidate = "/".join(parts[:i])
            ds = self._ds.get(candidate)
            if ds is not None and ds.passphrase is not None:
                return candidate
        return None

    def _id(self) -> int:
        self._next_id += 1
        return self._next_id - 1

    # --- pools and datasets ------------------------------------------------------------
    def _pool_query(self, filters: list[list[Any]] | None = None, options: Any = None) -> Any:
        rows = [
            {"id": i + 1, "name": p, "status": "ONLINE", "healthy": True}
            for i, p in enumerate(self.pools)
        ]
        return [r for r in rows if _match(r, filters or [])]

    def _shape(self, ds: _Ds) -> dict[str, Any]:
        root = self._root(ds.name)
        return {
            "id": ds.name,
            "name": ds.name,
            "pool": ds.name.split("/")[0],
            "type": "FILESYSTEM",
            "encrypted": root is not None,
            "encryption_root": root,
            "key_format": _prop("passphrase" if root else "none", "PASSPHRASE" if root else None),
            "locked": ds.locked,
            "recordsize": _prop(ds.recordsize, _human(ds.recordsize)),
            "compression": _prop(ds.compression, ds.compression.upper()),
            "quota": _prop(ds.quota, None if ds.quota is None else _human(ds.quota)),
            "atime": _prop(ds.atime, "ON" if ds.atime else "OFF"),
            "copies": _prop(ds.copies, str(ds.copies)),
            "casesensitivity": _prop(ds.casesensitivity, ds.casesensitivity.upper()),
            "acltype": _prop("nfsv4" if ds.acl else "posix", "NFSV4" if ds.acl else "POSIX"),
            "mountpoint": f"/mnt/{ds.name}",
        }

    def _pool_dataset_query(
        self, filters: list[list[Any]] | None = None, options: Any = None
    ) -> Any:
        rows = [self._shape(d) for d in self._ds.values() if _match(self._shape(d), filters or [])]
        extra = (options or {}).get("extra", {})
        if extra.get("retrieve_children") is False:  # TrueNAS then returns pool roots only
            rows = [r for r in rows if "/" not in r["id"]]
        return rows

    def _apply_props(self, ds: _Ds, payload: dict[str, Any]) -> None:
        if "recordsize" in payload:
            ds.recordsize = parse_size(payload["recordsize"])
        if "compression" in payload:
            ds.compression = str(payload["compression"]).lower()
        if "quota" in payload:
            ds.quota = payload["quota"] or None
        if "atime" in payload:
            ds.atime = payload["atime"] == "ON"
        if "copies" in payload:
            ds.copies = int(payload["copies"])

    def _pool_dataset_create(self, payload: dict[str, Any]) -> Any:
        name = payload["name"]
        parent = name.rsplit("/", 1)[0]
        if name in self._ds:
            raise MiddlewareError("pool.dataset.create", f"{name} exists")
        if parent not in self._ds:
            raise MiddlewareError("pool.dataset.create", f"parent of {name} does not exist")
        ds = _Ds(name)
        if payload.get("share_type") == "SMB":
            ds.share_type, ds.casesensitivity, ds.acl = "SMB", "insensitive", True
        elif "share_type" in payload:
            ds.share_type = payload["share_type"]
        if payload.get("encryption"):
            passphrase = payload.get("encryption_options", {}).get("passphrase")
            if not isinstance(passphrase, str) or len(passphrase) < 8:
                raise MiddlewareError(
                    "pool.dataset.create", "passphrase must be at least 8 characters"
                )
            ds.passphrase = passphrase
        self._apply_props(ds, payload)
        self._ds[name] = ds
        return self._shape(ds)

    def _pool_dataset_update(self, name: str, payload: dict[str, Any]) -> Any:
        ds = self._ds[name]
        if ds.locked:
            raise MiddlewareError("pool.dataset.update", f"{name} is locked")
        self._apply_props(ds, payload)
        return self._shape(ds)

    def _pool_dataset_unlock(self, name: str, options: dict[str, Any]) -> Any:
        given = {d["name"]: d.get("passphrase") for d in options["datasets"]}
        ds = self._ds[name]
        if ds.passphrase is None or given.get(name) != ds.passphrase:
            return {"unlocked": [], "failed": {name: {"error": "Invalid Key"}}}
        unlocked = [
            n for n, d in self._ds.items() if d.locked and (n == name or self._root(n) == name)
        ]
        for n in unlocked:
            self._ds[n].locked = False
        return {"unlocked": unlocked, "failed": {}}

    # --- filesystem --------------------------------------------------------------------
    def _ds_for_path(self, path: str) -> _Ds:
        name = path.removeprefix("/mnt/")
        if name not in self._ds or self._ds[name].locked:
            raise MiddlewareError("filesystem", f"{path} not found")
        return self._ds[name]

    def _filesystem_stat(self, path: str) -> Any:
        ds = self._ds_for_path(path)
        user, group = ds.owner
        return {"user": user, "group": group, "uid": 0, "gid": 0, "mode": 16877, "acl": ds.acl}

    def _filesystem_setperm(self, payload: dict[str, Any]) -> Any:
        ds = self._ds_for_path(payload["path"])
        if ds.acl and not payload.get("options", {}).get("stripacl"):
            raise MiddlewareError("filesystem.setperm", "extended ACL present; set stripacl")
        if payload["user"] not in self.users and payload["user"] != "root":
            raise MiddlewareError("filesystem.setperm", f"user {payload['user']} does not exist")
        ds.owner = (payload["user"], payload["group"])
        return None

    def _filesystem_chown(self, payload: dict[str, Any]) -> Any:
        ds = self._ds_for_path(payload["path"])
        if payload["user"] not in self.users and payload["user"] != "root":
            raise MiddlewareError("filesystem.chown", f"user {payload['user']} does not exist")
        ds.owner = (payload["user"], payload["group"])
        return None

    # --- users -------------------------------------------------------------------------
    def _user_query(self, filters: list[list[Any]] | None = None, options: Any = None) -> Any:
        rows = [
            {"id": i + 1, "username": u, "smb": self.smb_users} for i, u in enumerate(self.users)
        ]
        return [r for r in rows if _match(r, filters or [])]

    # --- SMB shares --------------------------------------------------------------------
    def _sharing_smb_query(
        self, filters: list[list[Any]] | None = None, options: Any = None
    ) -> Any:
        return [copy.deepcopy(s) for s in self._shares if _match(s, filters or [])]

    def _sharing_smb_create(self, payload: dict[str, Any]) -> Any:
        if not payload["path"].startswith("/mnt/") or payload["path"][5:] not in self._ds:
            raise MiddlewareError("sharing.smb.create", f"path {payload['path']} does not exist")
        share = {
            "id": self._id(),
            "purpose": "DEFAULT_SHARE",
            "options": {},
            "enabled": True,
            **payload,
        }
        self._shares.append(share)
        return copy.deepcopy(share)

    def _sharing_smb_update(self, share_id: int, payload: dict[str, Any]) -> Any:
        (share,) = [s for s in self._shares if s["id"] == share_id]
        share.update(payload)
        return copy.deepcopy(share)

    # --- tasks -------------------------------------------------------------------------
    def _pool_snapshottask_query(
        self, filters: list[list[Any]] | None = None, options: Any = None
    ) -> Any:
        return [copy.deepcopy(t) for t in self._snaps if _match(t, filters or [])]

    def _pool_snapshottask_create(self, payload: dict[str, Any]) -> Any:
        task = {
            "id": self._id(),
            "lifetime_value": 2,
            "lifetime_unit": "WEEK",
            "naming_schema": "auto-%Y-%m-%d_%H-%M",  # the TrueNAS default
            "enabled": True,
            "exclude": [],
            "allow_empty": True,
            **payload,
        }
        task["schedule"] = {
            "minute": "00",
            "hour": "*",
            "dom": "*",
            "month": "*",
            "dow": "*",
            "begin": "00:00",
            "end": "23:59",
            **payload.get("schedule", {}),
        }
        self._snaps.append(task)
        return copy.deepcopy(task)

    def _pool_snapshottask_update(self, task_id: int, payload: dict[str, Any]) -> Any:
        (task,) = [t for t in self._snaps if t["id"] == task_id]
        schedule = {**task["schedule"], **payload.get("schedule", {})}
        task.update(payload)
        task["schedule"] = schedule
        return copy.deepcopy(task)

    def _pool_scrub_query(self, filters: list[list[Any]] | None = None, options: Any = None) -> Any:
        return [copy.deepcopy(t) for t in self._scrubs if _match(t, filters or [])]

    def _pool_scrub_create(self, payload: dict[str, Any]) -> Any:
        names = {i + 1: p for i, p in enumerate(self.pools)}
        if any(t["pool"] == payload["pool"] for t in self._scrubs):
            raise MiddlewareError("pool.scrub.create", "a scrub task for this pool exists")
        task = {"id": self._id(), "threshold": 35, "description": "", "enabled": True, **payload}
        task["pool_name"] = names[payload["pool"]]
        task["schedule"] = {
            "minute": "00",
            "hour": "00",
            "dom": "*",
            "month": "*",
            "dow": "7",
            **payload.get("schedule", {}),
        }
        self._scrubs.append(task)
        return copy.deepcopy(task)

    def _pool_scrub_update(self, task_id: int, payload: dict[str, Any]) -> Any:
        (task,) = [t for t in self._scrubs if t["id"] == task_id]
        schedule = {**task["schedule"], **payload.get("schedule", {})}
        task.update(payload)
        task["schedule"] = schedule
        return copy.deepcopy(task)
