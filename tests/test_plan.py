from typing import Any

from midstate.model import Desired
from midstate.plan import Create, NotManaged, Problem, Update, make_plan
from tests.fake_nas import FakeNas

PW = {"command": ["pass", "show", "infra/nas/zfs/backups"]}


def desired(**overrides: Any) -> Desired:
    data: dict[str, Any] = {
        "datasets": [
            {
                "name": "tank/backups/timemachine/macmini",
                "share_type": "SMB",
                "quota": "1T",
                "owner": {"user": "tm-macmini", "group": "tm-macmini"},
            },
            {
                "name": "tank/backups/timemachine",
                "recordsize": "1M",
                "compression": "lz4",
                "quota": "2T",
            },
            {"name": "tank/backups", "encryption": {"passphrase": PW}},
        ],
        "users": [{"username": "tm-macmini"}],
        "smb_shares": [
            {
                "name": "timemachine-macmini",
                "path": "tank/backups/timemachine/macmini",
                "purpose": "TIMEMACHINE_SHARE",
            }
        ],
        "snapshot_tasks": [
            {"dataset": "tank/backups", "recursive": True, "schedule": "daily", "keep": "7d"}
        ],
        "scrub_tasks": [{"pool": "tank", "every_days": 14}, {"pool": "fast", "every_days": 14}],
    }
    data.update(overrides)
    return Desired.model_validate(data)


def nas(**kw: Any) -> FakeNas:
    kw.setdefault("pools", ["tank", "fast"])
    kw.setdefault("users", ["tm-macmini"])
    return FakeNas(**kw)


def build(fake: FakeNas) -> None:
    """Make the NAS match desired() by hand, with API calls as an admin would."""
    fake.call(
        "pool.dataset.create",
        {
            "name": "tank/backups",
            "encryption": True,
            "inherit_encryption": False,
            "encryption_options": {"passphrase": "passphrase-1"},
        },
    )
    fake.call(
        "pool.dataset.create",
        {
            "name": "tank/backups/timemachine",
            "recordsize": "1M",
            "compression": "LZ4",
            "quota": 2 * 2**40,
        },
    )
    fake.call(
        "pool.dataset.create",
        {"name": "tank/backups/timemachine/macmini", "share_type": "SMB", "quota": 2**40},
    )
    fake.job(
        "filesystem.chown",
        {
            "path": "/mnt/tank/backups/timemachine/macmini",
            "user": "tm-macmini",
            "group": "tm-macmini",
            "options": {},
        },
    )
    fake.call(
        "sharing.smb.create",
        {
            "name": "timemachine-macmini",
            "path": "/mnt/tank/backups/timemachine/macmini",
            "purpose": "TIMEMACHINE_SHARE",
        },
    )
    fake.call(
        "pool.snapshottask.create",
        {
            "dataset": "tank/backups",
            "recursive": True,
            "lifetime_value": 7,
            "lifetime_unit": "DAY",
            "naming_schema": "auto-daily-%Y-%m-%d_%H-%M",
            "schedule": {"minute": "00", "hour": "00", "dom": "*", "month": "*", "dow": "*"},
        },
    )
    for task in fake.call("pool.scrub.query", []):  # pool.create made one per pool
        fake.call("pool.scrub.update", task["id"], {"threshold": 13})
    fake.calls.clear()


def test_empty_nas_plans_creates_in_order() -> None:
    plan = make_plan(desired(), nas())
    kinds = [(c.kind, c.name) for c in plan.changes]
    assert kinds == [
        ("dataset", "tank/backups"),
        ("dataset", "tank/backups/timemachine"),
        ("dataset", "tank/backups/timemachine/macmini"),
        ("owner", "tank/backups/timemachine/macmini"),
        ("smb_share", "timemachine-macmini"),
        ("snapshot_task", "tank/backups"),
        ("scrub_task", "tank"),
        ("scrub_task", "fast"),
    ]
    assert all(isinstance(c, Create) for c in plan.changes if c.kind != "scrub_task")
    assert all(isinstance(c, Update) for c in plan.changes if c.kind == "scrub_task")
    assert plan.exit_code() == 2


def test_create_payloads_hold_api_values_and_secret_refs() -> None:
    plan = make_plan(desired(), nas())
    by = {(c.kind, c.name): c for c in plan.changes if isinstance(c, Create)}
    enc = by[("dataset", "tank/backups")].payload
    assert enc["encryption"] is True and enc["inherit_encryption"] is False
    assert enc["encryption_options"]["passphrase"].command == [
        "pass",
        "show",
        "infra/nas/zfs/backups",
    ]
    tm = by[("dataset", "tank/backups/timemachine")].payload
    assert tm == {
        "name": "tank/backups/timemachine",
        "type": "FILESYSTEM",
        "recordsize": "1M",
        "compression": "LZ4",
        "quota": 2 * 2**40,
    }
    scrub = next(c for c in plan.changes if c.kind == "scrub_task" and c.name == "tank")
    assert isinstance(scrub, Update) and scrub.payload["threshold"] == 13
    snap = by[("snapshot_task", "tank/backups")].payload
    assert (snap["lifetime_value"], snap["lifetime_unit"]) == (7, "DAY")
    assert snap["schedule"] == {"minute": "00", "hour": "00", "dom": "*", "month": "*", "dow": "*"}


def test_second_plan_after_matching_state_is_empty() -> None:
    fake = nas()
    build(fake)
    plan = make_plan(desired(), fake)
    assert plan.changes == [], plan.changes
    assert plan.exit_code() == 0


def test_quota_drift_is_one_update() -> None:
    fake = nas()
    build(fake)
    fake.call("pool.dataset.update", "tank/backups/timemachine", {"quota": 2**40})
    plan = make_plan(desired(), fake)
    (change,) = plan.changes
    assert isinstance(change, Update)
    assert change.fields == {"quota": (2**40, 2 * 2**40)}
    assert change.payload == {"quota": 2 * 2**40}


def test_locked_dataset_is_only_a_problem() -> None:
    fake = nas()
    build(fake)
    fake.lock("tank/backups")
    plan = make_plan(desired(), fake)
    problems = [c for c in plan.changes if isinstance(c, Problem)]
    assert [p.name for p in problems] == ["tank/backups"]
    assert "midstate unlock tank/backups" in problems[0].message
    assert not any(
        isinstance(c, (Create, Update)) and c.kind in ("dataset", "owner") for c in plan.changes
    )
    assert plan.exit_code() == 1


def test_share_type_change_is_a_problem_not_an_update() -> None:
    fake = nas()
    build(fake)
    d = desired()
    changed = [
        x.model_copy(update={"share_type": "GENERIC"}) if x.name.endswith("macmini") else x
        for x in d.datasets
    ]
    plan = make_plan(d.model_copy(update={"datasets": changed}), fake)
    (change,) = plan.changes
    assert isinstance(change, Problem) and "share_type" in change.message


def test_encryption_on_existing_plain_dataset_is_a_problem() -> None:
    fake = nas()
    fake.call("pool.dataset.create", {"name": "tank/backups"})
    plan = make_plan(
        desired(
            datasets=[{"name": "tank/backups", "encryption": {"passphrase": PW}}],
            smb_shares=[],
            users=[],
            scrub_tasks=[],
            snapshot_tasks=[],
        ),
        fake,
    )
    (change,) = [c for c in plan.changes if not isinstance(c, NotManaged)]
    assert isinstance(change, Problem) and "encryption" in change.message


def test_missing_pool_is_a_problem() -> None:
    plan = make_plan(desired(), nas(pools=["fast"]))
    problems = [c for c in plan.changes if isinstance(c, Problem)]
    assert any(p.name == "tank/backups" and "pool tank" in p.message for p in problems)
    assert any(p.kind == "scrub_task" and p.name == "tank" for p in problems)
    assert not any(isinstance(c, Create) and c.kind == "dataset" for c in plan.changes)


def test_missing_parent_is_a_problem() -> None:
    plan = make_plan(
        desired(
            datasets=[{"name": "tank/a/b"}],
            smb_shares=[],
            users=[],
            snapshot_tasks=[],
            scrub_tasks=[],
        ),
        nas(),
    )
    (change,) = [c for c in plan.changes if not isinstance(c, NotManaged)]
    assert isinstance(change, Problem) and "tank/a" in change.message


def test_missing_user_is_a_problem() -> None:
    plan = make_plan(desired(), nas(users=[]))
    problems = [c for c in plan.changes if isinstance(c, Problem)]
    assert [(p.kind, p.name) for p in problems] == [("user", "tm-macmini")]
    assert "by hand" in problems[0].message


def test_user_without_smb_is_a_problem() -> None:
    plan = make_plan(desired(), nas(smb_users=False))
    assert any(isinstance(c, Problem) and c.kind == "user" for c in plan.changes)


def test_unknown_dataset_is_not_managed_and_exit_0() -> None:
    fake = nas()
    build(fake)
    fake.call("pool.dataset.create", {"name": "tank/old"})
    fake.calls.clear()
    plan = make_plan(desired(), fake)
    assert plan.changes == [NotManaged("dataset", "tank/old")]
    assert plan.exit_code() == 0


def test_owner_drift_is_a_chown() -> None:
    fake = nas()
    build(fake)
    fake.job(
        "filesystem.chown",
        {
            "path": "/mnt/tank/backups/timemachine/macmini",
            "user": "root",
            "group": "root",
            "options": {},
        },
    )
    plan = make_plan(desired(), fake)
    (change,) = plan.changes
    assert isinstance(change, Create) and change.kind == "owner"
    assert change.payload == {
        "path": "/mnt/tank/backups/timemachine/macmini",
        "user": "tm-macmini",
        "group": "tm-macmini",
        "options": {},
    }


def test_plan_makes_no_write_calls() -> None:
    fake = nas()
    build(fake)
    make_plan(desired(), fake)
    make_plan(desired(), nas())
    assert fake.write_calls() == []
