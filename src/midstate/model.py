"""The desired state: typed, validated, no I/O."""

from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

_UNITS = {"": 1, "K": 2**10, "M": 2**20, "G": 2**30, "T": 2**40, "P": 2**50}
_SIZE = re.compile(r"^(\d+)([KMGTP]?)(?:I?B)?$")


def parse_size(text: str | int) -> int:
    """Return a size in bytes. All units are binary, as ZFS reads them: 2T = 2TB = 2TiB."""
    if isinstance(text, bool):
        raise ValueError("a size cannot be a boolean")
    if isinstance(text, int):
        if text < 0:
            raise ValueError(f"size {text} is negative")
        return text
    match = _SIZE.match(text.strip().upper())
    if not match:
        raise ValueError(f"size {text!r} is not a whole number with K, M, G, T or P")
    return int(match.group(1)) * _UNITS[match.group(2)]


Size = Annotated[int, BeforeValidator(parse_size)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CommandSecret(_Model):
    """A secret is the first line that this command prints. It runs without a shell."""

    command: list[str] = Field(min_length=1)


class EnvSecret(_Model):
    """A secret is the value of this environment variable."""

    env: str = Field(min_length=1)


SecretRef = CommandSecret | EnvSecret


class Encryption(_Model):
    passphrase: SecretRef


class Owner(_Model):
    user: str
    group: str


class Dataset(_Model):
    name: str
    recordsize: Size | None = None
    compression: Literal["off", "lz4", "zstd", "gzip"] | None = None
    quota: Size | None = None
    atime: bool | None = None
    copies: Literal[1, 2, 3] | None = None
    share_type: Literal["GENERIC", "SMB"] | None = None
    encryption: Encryption | None = None
    owner: Owner | None = None

    @model_validator(mode="after")
    def _not_a_pool_root(self) -> Dataset:
        if "/" not in self.name.strip("/"):
            raise ValueError(f"{self.name}: a pool root is not a dataset of midstate")
        return self

    @property
    def pool(self) -> str:
        return self.name.split("/", 1)[0]


_KEEP = re.compile(r"^(\d+)([hdwmy])$")
_KEEP_UNITS = {"h": "HOUR", "d": "DAY", "w": "WEEK", "m": "MONTH", "y": "YEAR"}


class SnapshotTask(_Model):
    dataset: str
    recursive: bool
    schedule: Literal["hourly", "daily", "weekly"]
    keep: Annotated[str, Field(pattern=_KEEP.pattern)]

    def lifetime(self) -> tuple[int, str]:
        match = _KEEP.match(self.keep)
        assert match  # the field pattern guarantees it
        return int(match.group(1)), _KEEP_UNITS[match.group(2)]


class ScrubTask(_Model):
    pool: str
    every_days: int = Field(ge=1, le=365)


class SmbShare(_Model):
    name: str
    path: str
    purpose: Literal["DEFAULT_SHARE", "TIMEMACHINE_SHARE"] = "DEFAULT_SHARE"
    timemachine_quota: Size | None = None


class User(_Model):
    """A user that must exist. midstate does not create users."""

    username: str
    smb: bool = True


def _duplicates(names: list[str]) -> list[str]:
    return sorted({n for n in names if names.count(n) > 1})


class Desired(_Model):
    datasets: list[Dataset] = []
    snapshot_tasks: list[SnapshotTask] = []
    scrub_tasks: list[ScrubTask] = []
    smb_shares: list[SmbShare] = []
    users: list[User] = []

    @model_validator(mode="after")
    def _cross_checks(self) -> Desired:
        errors: list[str] = []
        for kind, names in (
            ("dataset", [d.name for d in self.datasets]),
            ("SMB share", [s.name for s in self.smb_shares]),
            ("user", [u.username for u in self.users]),
            ("scrub task for pool", [t.pool for t in self.scrub_tasks]),
            (
                "snapshot task (dataset, schedule)",
                [f"{t.dataset} {t.schedule}" for t in self.snapshot_tasks],
            ),
        ):
            errors += [f"{kind} {n} is listed twice" for n in _duplicates(names)]
        datasets = {d.name for d in self.datasets}
        users = {u.username for u in self.users}
        for share in self.smb_shares:
            if share.path not in datasets:
                errors.append(f"SMB share {share.name}: path {share.path} is not a listed dataset")
        for d in self.datasets:
            if d.owner and d.owner.user not in users:
                errors.append(f"dataset {d.name}: owner {d.owner.user} is not a listed user")
        for task in self.snapshot_tasks:
            if task.dataset not in datasets:
                errors.append(f"snapshot task: dataset {task.dataset} is not a listed dataset")
        if errors:
            raise ValueError("; ".join(errors))
        return self
