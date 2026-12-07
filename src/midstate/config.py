"""Load the desired state from a directory of YAML files."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ValidationError

from midstate.model import Dataset, Desired, ScrubTask, SmbShare, SnapshotTask, User

SECTIONS: dict[str, type[BaseModel]] = {
    "datasets": Dataset,
    "snapshot_tasks": SnapshotTask,
    "scrub_tasks": ScrubTask,
    "smb_shares": SmbShare,
    "users": User,
}


class ConfigError(Exception):
    """The files do not describe a valid desired state. The message names the file."""


def _errors(err: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" if e["loc"] else e["msg"]
        for e in err.errors()
    )


def load_dir(path: Path) -> Desired:
    """Read every *.yaml and *.yml file in path, in name order, and join their lists."""
    if not path.is_dir():
        raise ConfigError(f"{path}: not a directory")
    joined: dict[str, list[Any]] = {key: [] for key in SECTIONS}
    files = sorted(p for p in path.iterdir() if p.suffix in (".yaml", ".yml") and p.is_file())
    for file in files:
        try:
            data = yaml.safe_load(file.read_text()) or {}
        except yaml.YAMLError as err:
            raise ConfigError(f"{file.name}: not valid YAML: {err}") from None
        if not isinstance(data, dict):
            raise ConfigError(f"{file.name}: the top level must be a mapping")
        for key, items in data.items():
            if key not in SECTIONS:
                raise ConfigError(
                    f"{file.name}: unknown key {key!r}; allowed: {', '.join(SECTIONS)}"
                )
            if not isinstance(items, list):
                raise ConfigError(f"{file.name}: {key} must be a list")
            for index, item in enumerate(items):
                try:
                    joined[key].append(SECTIONS[key].model_validate(item))
                except ValidationError as err:
                    raise ConfigError(f"{file.name}: {key}[{index}]: {_errors(err)}") from None
    try:
        return Desired(**joined)
    except ValidationError as err:
        raise ConfigError(f"{path}: {_errors(err)}") from None
