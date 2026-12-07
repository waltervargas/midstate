from typing import Any

import pytest
from pydantic import ValidationError

from midstate.model import (
    CommandSecret,
    Dataset,
    Desired,
    EnvSecret,
    SnapshotTask,
    parse_size,
)


def test_parse_size_binary_units() -> None:
    assert parse_size("2T") == 2 * 2**40
    assert parse_size("2TiB") == 2 * 2**40
    assert parse_size("2TB") == 2 * 2**40
    assert parse_size("1M") == 2**20
    assert parse_size("128K") == 128 * 2**10
    assert parse_size("512") == 512
    assert parse_size(512) == 512


@pytest.mark.parametrize("bad", ["", "abc", "-1M", "1.5.2G", "1.5G", "2X"])
def test_parse_size_rejects(bad: str) -> None:
    with pytest.raises(ValueError):
        parse_size(bad)


def test_dataset_sizes_are_bytes() -> None:
    d = Dataset.model_validate({"name": "tank/x", "recordsize": "1M", "quota": "2T"})
    assert d.recordsize == 2**20
    assert d.quota == 2 * 2**40
    assert d.pool == "tank"


def test_dataset_unknown_field_is_an_error() -> None:
    with pytest.raises(ValidationError, match="recordsise"):
        Dataset.model_validate({"name": "tank/x", "recordsise": "1M"})


def test_snapshot_keep_maps_to_lifetime() -> None:
    task = SnapshotTask(dataset="tank/b", recursive=True, schedule="daily", keep="7d")
    assert task.lifetime() == (7, "DAY")
    assert SnapshotTask(
        dataset="tank/b", recursive=False, schedule="hourly", keep="24h"
    ).lifetime() == (24, "HOUR")
    assert SnapshotTask(
        dataset="tank/b", recursive=False, schedule="weekly", keep="4w"
    ).lifetime() == (4, "WEEK")
    assert SnapshotTask(
        dataset="tank/b", recursive=False, schedule="daily", keep="12m"
    ).lifetime() == (12, "MONTH")


def test_snapshot_keep_rejects_bad_value() -> None:
    with pytest.raises(ValidationError):
        SnapshotTask(dataset="tank/b", recursive=True, schedule="daily", keep="7x")


def _desired(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "datasets": [
            {
                "name": "tank/backups",
                "encryption": {"passphrase": {"command": ["pass", "show", "x"]}},
            },
            {
                "name": "tank/backups/tm",
                "share_type": "SMB",
                "owner": {"user": "tm", "group": "tm"},
            },
        ],
        "smb_shares": [{"name": "tm", "path": "tank/backups/tm", "purpose": "TIMEMACHINE_SHARE"}],
        "users": [{"username": "tm"}],
        "snapshot_tasks": [
            {"dataset": "tank/backups", "recursive": True, "schedule": "daily", "keep": "7d"}
        ],
        "scrub_tasks": [{"pool": "tank", "every_days": 14}],
    }
    base.update(overrides)
    return base


def test_desired_valid() -> None:
    d = Desired.model_validate(_desired())
    assert [x.name for x in d.datasets] == ["tank/backups", "tank/backups/tm"]


def test_share_path_must_be_a_managed_dataset() -> None:
    bad = _desired(
        smb_shares=[{"name": "tm", "path": "tank/other", "purpose": "TIMEMACHINE_SHARE"}]
    )
    with pytest.raises(ValidationError, match=r"tm.*tank/other"):
        Desired.model_validate(bad)


def test_owner_user_must_be_listed() -> None:
    with pytest.raises(ValidationError, match="tm"):
        Desired.model_validate(_desired(users=[]))


def test_task_dataset_must_be_listed() -> None:
    bad = _desired(
        snapshot_tasks=[
            {"dataset": "tank/nope", "recursive": True, "schedule": "daily", "keep": "7d"}
        ]
    )
    with pytest.raises(ValidationError, match="tank/nope"):
        Desired.model_validate(bad)


def test_pool_root_is_not_a_dataset() -> None:
    with pytest.raises(ValidationError, match="pool root"):
        Dataset.model_validate({"name": "tank"})


def test_duplicate_dataset_names_refused() -> None:
    bad = _desired(
        datasets=[{"name": "tank/a"}, {"name": "tank/a"}],
        smb_shares=[],
        users=[],
        snapshot_tasks=[],
    )
    with pytest.raises(ValidationError, match="tank/a"):
        Desired.model_validate(bad)


def test_secret_ref_command_or_env_only() -> None:
    ok1 = Dataset.model_validate(
        {"name": "tank/a", "encryption": {"passphrase": {"command": ["pass", "show", "a"]}}}
    )
    ok2 = Dataset.model_validate(
        {"name": "tank/a", "encryption": {"passphrase": {"env": "PASS_A"}}}
    )
    assert ok1.encryption is not None and isinstance(ok1.encryption.passphrase, CommandSecret)
    assert ok2.encryption is not None and isinstance(ok2.encryption.passphrase, EnvSecret)
    bads: list[dict[str, Any]] = [
        {},
        {"value": "x"},
        {"command": []},
        {"command": ["a"], "env": "B"},
    ]
    for bad in bads:
        with pytest.raises(ValidationError):
            Dataset.model_validate({"name": "tank/a", "encryption": {"passphrase": bad}})
