import pytest

from midstate.apply import ApplyRefused, apply_plan, unlock
from midstate.model import CommandSecret, SecretRef
from midstate.plan import make_plan
from midstate.ports import MiddlewareError, SecretError
from tests.fake_nas import FakeNas
from tests.test_plan import desired, nas

PASSPHRASE = "correct-horse-battery"


class Secrets:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.asked: list[SecretRef] = []

    def get(self, ref: SecretRef) -> str:
        self.asked.append(ref)
        if self.fail:
            raise SecretError("secret command 'pass show infra/nas/zfs/backups' failed with exit 1")
        return PASSPHRASE


def test_apply_then_plan_is_empty() -> None:
    fake = nas()
    log: list[str] = []
    made = apply_plan(make_plan(desired(), fake), fake, Secrets(), log.append)
    assert made == 8
    assert make_plan(desired(), fake).exit_code() == 0


def test_apply_refuses_with_problems() -> None:
    fake = nas(users=[])
    with pytest.raises(ApplyRefused):
        apply_plan(make_plan(desired(), fake), fake, Secrets(), lambda _: None)
    assert fake.write_calls() == []


def test_partial_apply_then_plan_shows_the_rest() -> None:
    fake = nas(fail_on_write=3)
    log: list[str] = []
    with pytest.raises(MiddlewareError):
        apply_plan(make_plan(desired(), fake), fake, Secrets(), log.append)
    assert "stopped after 2 of 8 changes" in log[-1]
    rest = make_plan(desired(), fake)
    assert [(c.kind, c.name) for c in rest.changes] == [
        ("dataset", "tank/backups/timemachine/macmini"),
        ("setperm", "tank/backups/timemachine/macmini"),
        ("smb_share", "timemachine-macmini"),
        ("snapshot_task", "tank/backups"),
        ("scrub_task", "tank"),
        ("scrub_task", "fast"),
    ]


def test_secret_failure_stops_before_the_create() -> None:
    fake = nas()
    log: list[str] = []
    with pytest.raises(SecretError, match="pass show"):
        apply_plan(make_plan(desired(), fake), fake, Secrets(fail=True), log.append)
    assert fake.write_calls() == []
    assert PASSPHRASE not in "\n".join(log)


def test_passphrase_reaches_the_create_payload_only() -> None:
    fake = nas()
    log: list[str] = []
    apply_plan(make_plan(desired(), fake), fake, Secrets(), log.append)
    creates = [p for m, p in fake.calls if m == "pool.dataset.create"]
    assert creates[0][0]["encryption_options"] == {"passphrase": PASSPHRASE}
    assert all("encryption_options" not in p[0] for p in creates[1:])
    assert PASSPHRASE not in "\n".join(log)


def test_apply_reads_secret_only_for_the_create_that_needs_it() -> None:
    fake = nas()
    secrets = Secrets()
    apply_plan(make_plan(desired(), fake), fake, secrets, lambda _: None)
    assert secrets.asked == [CommandSecret(command=["pass", "show", "infra/nas/zfs/backups"])]


def test_unlock_returns_unlocked_names() -> None:
    fake = nas()
    apply_plan(make_plan(desired(), fake), fake, Secrets(), lambda _: None)
    fake.lock("tank/backups")
    assert unlock("tank/backups", desired(), fake, Secrets()) == [
        "tank/backups",
        "tank/backups/timemachine",
        "tank/backups/timemachine/macmini",
    ]
    assert make_plan(desired(), fake).exit_code() == 0


def test_unlock_wrong_passphrase_fails_without_value() -> None:
    fake = FakeNas(pools=["tank"], users=["tm-macmini"])
    apply_plan(make_plan(desired(scrub_tasks=[]), fake), fake, Secrets(), lambda _: None)
    fake.lock("tank/backups")

    class Wrong(Secrets):
        def get(self, ref: SecretRef) -> str:
            return "wrong-passphrase"

    with pytest.raises(MiddlewareError) as err:
        unlock("tank/backups", desired(), fake, Wrong())
    assert "wrong-passphrase" not in str(err.value)


def test_unlock_refuses_unencrypted_or_unknown_dataset() -> None:
    fake = nas()
    with pytest.raises(ValueError, match="tank/backups/timemachine"):
        unlock("tank/backups/timemachine", desired(), fake, Secrets())
    with pytest.raises(ValueError, match="tank/nope"):
        unlock("tank/nope", desired(), fake, Secrets())
