import pytest

from midstate.ports import MiddlewareError
from tests.fake_nas import FakeNas


def test_fake_nas_dataset_shape() -> None:
    nas = FakeNas(pools=["tank"])
    nas.call("pool.dataset.create", {"name": "tank/a", "type": "FILESYSTEM", "recordsize": "1M"})
    (ds,) = nas.call("pool.dataset.query", [["id", "=", "tank/a"]])
    assert ds["recordsize"]["parsed"] == 1048576
    assert ds["recordsize"]["value"] == "1M"
    assert ds["quota"]["parsed"] is None
    assert ds["compression"]["parsed"] == "lz4"
    assert ds["casesensitivity"]["parsed"] == "sensitive"
    assert ds["encrypted"] is False and ds["locked"] is False


def test_fake_nas_lists_pool_roots() -> None:
    nas = FakeNas(pools=["tank", "fast"])
    assert sorted(d["id"] for d in nas.call("pool.dataset.query", [])) == ["fast", "tank"]
    assert [p["name"] for p in nas.call("pool.query", [])] == ["tank", "fast"]


def test_fake_nas_smb_dataset_is_insensitive() -> None:
    nas = FakeNas(pools=["tank"])
    nas.call("pool.dataset.create", {"name": "tank/a", "share_type": "SMB"})
    (ds,) = nas.call("pool.dataset.query", [["id", "=", "tank/a"]])
    assert ds["casesensitivity"]["parsed"] == "insensitive"
    assert ds["acltype"]["parsed"] == "nfsv4"


def test_fake_nas_needs_parent() -> None:
    nas = FakeNas(pools=["tank"])
    with pytest.raises(MiddlewareError):
        nas.call("pool.dataset.create", {"name": "tank/a/b"})


def test_fake_nas_encryption_and_unlock() -> None:
    nas = FakeNas(pools=["tank"])
    nas.call(
        "pool.dataset.create",
        {
            "name": "tank/b",
            "encryption": True,
            "inherit_encryption": False,
            "encryption_options": {"passphrase": "pw-long-enough"},
        },
    )
    nas.call("pool.dataset.create", {"name": "tank/b/c"})
    nas.lock("tank/b")
    child = nas.call("pool.dataset.query", [["id", "=", "tank/b/c"]])[0]
    assert child["locked"] is True and child["encryption_root"] == "tank/b"
    result = nas.job(
        "pool.dataset.unlock",
        "tank/b",
        {"datasets": [{"name": "tank/b", "passphrase": "pw-long-enough"}], "recursive": True},
    )
    assert sorted(result["unlocked"]) == ["tank/b", "tank/b/c"]


def test_fake_nas_refuses_delete() -> None:
    nas = FakeNas(pools=["tank"])
    for method in ("pool.dataset.delete", "pool.create", "user.create", "sharing.smb.delete"):
        with pytest.raises(AssertionError):
            nas.call(method, "x")


def test_fake_nas_unknown_method() -> None:
    with pytest.raises(MiddlewareError):
        FakeNas(pools=["tank"]).call("no.such.method")


def test_fake_nas_fails_nth_write() -> None:
    nas = FakeNas(pools=["tank"], fail_on_write=2)
    nas.call("pool.dataset.create", {"name": "tank/a"})
    with pytest.raises(MiddlewareError):
        nas.call("pool.dataset.create", {"name": "tank/b"})
    assert [d["id"] for d in nas.call("pool.dataset.query", [["id", "=", "tank/b"]])] == []


def test_fake_nas_setperm_and_stat() -> None:
    nas = FakeNas(pools=["tank"], users=["tm"])
    nas.call("pool.dataset.create", {"name": "tank/a"})
    assert nas.call("filesystem.stat", "/mnt/tank/a")["user"] == "root"
    nas.job(
        "filesystem.setperm", {"path": "/mnt/tank/a", "user": "tm", "group": "tm", "options": {}}
    )
    assert nas.call("filesystem.stat", "/mnt/tank/a")["user"] == "tm"
