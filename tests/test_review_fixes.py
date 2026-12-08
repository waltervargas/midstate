"""Tests for the findings of the whole-branch review (I-1 to I-4, M-5)."""

import json
import ssl
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
import trustme
from websockets.sync.server import ServerConnection, serve

from midstate.adapters.websocket import WebSocketMiddleware, make_ssl_context
from midstate.apply import apply_plan
from midstate.model import Desired
from midstate.plan import Create, NotManaged, Problem, Update, make_plan
from tests.fake_nas import FakeNas
from tests.test_apply import Secrets
from tests.test_plan import desired, nas


def test_two_snapshot_tasks_on_one_dataset_converge() -> None:
    d = Desired.model_validate(
        {
            "datasets": [{"name": "tank/a"}],
            "snapshot_tasks": [
                {"dataset": "tank/a", "recursive": True, "schedule": "hourly", "keep": "24h"},
                {"dataset": "tank/a", "recursive": True, "schedule": "daily", "keep": "7d"},
            ],
        }
    )
    fake = FakeNas(pools=["tank"])
    apply_plan(make_plan(d, fake), fake, Secrets(), lambda _: None)
    assert make_plan(d, fake).exit_code() == 0
    schemas = sorted(t["naming_schema"] for t in fake.call("pool.snapshottask.query", []))
    assert schemas == ["auto-daily-%Y-%m-%d_%H-%M", "auto-hourly-%Y-%m-%d_%H-%M"]


def test_duplicate_snapshot_schedule_is_refused() -> None:
    with pytest.raises(ValueError, match="tank/a"):
        Desired.model_validate(
            {
                "datasets": [{"name": "tank/a"}],
                "snapshot_tasks": [
                    {"dataset": "tank/a", "recursive": True, "schedule": "daily", "keep": "7d"},
                    {"dataset": "tank/a", "recursive": False, "schedule": "daily", "keep": "1m"},
                ],
            }
        )


def test_create_under_a_locked_unlisted_parent_is_a_problem() -> None:
    fake = FakeNas(pools=["tank"])
    fake.call(
        "pool.dataset.create",
        {
            "name": "tank/enc",
            "encryption": True,
            "encryption_options": {"passphrase": "passphrase-1"},
        },
    )
    fake.call("pool.dataset.create", {"name": "tank/enc/a"})
    fake.lock("tank/enc")
    d = Desired.model_validate({"datasets": [{"name": "tank/enc/a/new"}]})
    plan = make_plan(d, fake)
    assert [c for c in plan.changes if not isinstance(c, NotManaged)] == [
        Problem("dataset", "tank/enc", "locked: run midstate unlock tank/enc")
    ]


def test_owner_of_smb_dataset_uses_chown_and_keeps_the_acl() -> None:
    fake = nas()
    apply_plan(make_plan(desired(), fake), fake, Secrets(), lambda _: None)
    methods = [m for m, _ in fake.calls]
    assert "filesystem.chown" in methods and "filesystem.setperm" not in methods
    assert fake.call("filesystem.stat", "/mnt/tank/backups/timemachine/macmini")["acl"] is True
    assert make_plan(desired(), fake).exit_code() == 0


def test_fake_setperm_fails_on_an_acl_like_truenas() -> None:
    fake = FakeNas(pools=["tank"], users=["tm"])
    fake.call("pool.dataset.create", {"name": "tank/s", "share_type": "SMB"})
    with pytest.raises(Exception, match="stripacl"):
        fake.job(
            "filesystem.setperm",
            {"path": "/mnt/tank/s", "user": "tm", "group": "tm", "options": {}},
        )


def test_pools_come_with_a_default_scrub_task_that_plan_updates() -> None:
    plan = make_plan(desired(), nas())
    scrubs = [c for c in plan.changes if c.kind == "scrub_task"]
    assert all(isinstance(c, Update) for c in scrubs)
    assert scrubs[0].fields == {"threshold": (35, 13)}  # type: ignore[union-attr]
    assert not any(isinstance(c, Create) and c.kind == "scrub_task" for c in plan.changes)


def test_fake_hides_children_when_retrieve_children_is_false() -> None:
    """Seen on TrueNAS 25.10 (VM, 2026-12-09): retrieve_children false returns only pool roots."""
    fake = nas()
    fake.call("pool.dataset.create", {"name": "tank/a"})
    ids = [
        d["id"]
        for d in fake.call("pool.dataset.query", [], {"extra": {"retrieve_children": False}})
    ]
    assert "tank/a" not in ids


def test_plan_sees_datasets_below_the_pool_root() -> None:
    fake = nas()
    apply_plan(make_plan(desired(), fake), fake, Secrets(), lambda _: None)
    assert make_plan(desired(), fake).exit_code() == 0


def _big(ws: ServerConnection) -> None:
    for raw in ws:
        req = json.loads(raw)
        result = True if req["method"] == "auth.login_with_api_key" else "x" * (3 * 2**20)
        ws.send(json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": result}))


@pytest.fixture
def big_server(tmp_path: Path) -> Iterator[tuple[str, Path]]:
    ca = trustme.CA()
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ca.issue_cert("localhost").configure_cert(ctx)
    ca.cert_pem.write_to_path(str(tmp_path / "ca.pem"))
    with serve(_big, "localhost", 0, ssl=ctx, max_size=None) as srv:
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        yield f"localhost:{srv.socket.getsockname()[1]}", tmp_path / "ca.pem"
        srv.shutdown()


def test_large_answer_is_read(big_server: tuple[str, Path]) -> None:
    host, ca = big_server
    with WebSocketMiddleware(host, "k", make_ssl_context(ca)) as mw:
        assert len(mw.call("pool.dataset.query", [])) == 3 * 2**20


def test_fake_dataset_shape_has_no_share_type_like_truenas() -> None:
    """Seen on TrueNAS 25.10 (VM, 2026-12-09): SMB shows as casesensitivity and acltype only."""
    fake = nas()
    fake.call("pool.dataset.create", {"name": "tank/s", "share_type": "SMB"})
    (row,) = fake.call("pool.dataset.query", [["id", "=", "tank/s"]])
    assert "share_type" not in row
    assert row["casesensitivity"]["parsed"] == "insensitive"
    assert row["acltype"]["parsed"] == "nfsv4"
