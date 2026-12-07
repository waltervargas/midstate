"""Live tests against a throwaway TrueNAS 25.10 VM (docs/live-tests.md). Never point them at a
NAS with data: the teardown deletes the test datasets with the admin key."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from midstate.adapters.secrets import ProcessSecretSource
from midstate.adapters.websocket import WebSocketMiddleware, make_ssl_context
from midstate.apply import apply_plan, unlock
from midstate.model import Desired
from midstate.plan import Problem, make_plan
from midstate.ports import MiddlewareError

pytestmark = pytest.mark.live
ENV = (
    "MIDSTATE_LIVE_HOST",
    "MIDSTATE_LIVE_API_KEY",
    "MIDSTATE_LIVE_ADMIN_KEY",
    "MIDSTATE_LIVE_CA_FILE",
)
if not all(os.environ.get(name) for name in ENV):
    pytest.skip("set " + ", ".join(ENV) + " to run the live tests", allow_module_level=True)

HOST = os.environ["MIDSTATE_LIVE_HOST"]
CA = Path(os.environ["MIDSTATE_LIVE_CA_FILE"])
USER = os.environ.get("MIDSTATE_LIVE_SMB_USER", "tm-live")


def connect(key_env: str) -> WebSocketMiddleware:
    return WebSocketMiddleware(HOST, os.environ[key_env], make_ssl_context(CA), poll=0.5)


@pytest.fixture
def prefix(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    name = f"tank/midstate-live-{uuid.uuid4().hex[:8]}"
    monkeypatch.setenv("MIDSTATE_LIVE_PASSPHRASE", "live-test-passphrase")
    yield name
    with connect("MIDSTATE_LIVE_ADMIN_KEY") as admin:
        share = name.replace("/", "-")
        for s in admin.call("sharing.smb.query", [["name", "=", share]]):
            admin.call("sharing.smb.delete", s["id"])
        for t in admin.call("pool.snapshottask.query", [["dataset", "=", name]]):
            admin.call("pool.snapshottask.delete", t["id"])
        if admin.call("pool.dataset.query", [["id", "=", name]]):
            admin.call("pool.dataset.delete", name, {"recursive": True, "force": True})


def desired(prefix: str) -> Desired:
    return Desired.model_validate(
        {
            "datasets": [
                {"name": prefix, "encryption": {"passphrase": {"env": "MIDSTATE_LIVE_PASSPHRASE"}}},
                {
                    "name": f"{prefix}/tm",
                    "share_type": "SMB",
                    "quota": "1G",
                    "recordsize": "1M",
                    "owner": {"user": USER, "group": USER},
                },
            ],
            "users": [{"username": USER}],
            "smb_shares": [
                {
                    "name": prefix.replace("/", "-"),
                    "path": f"{prefix}/tm",
                    "purpose": "TIMEMACHINE_SHARE",
                    "timemachine_quota": "1G",
                }
            ],
            "snapshot_tasks": [
                {"dataset": prefix, "recursive": True, "schedule": "daily", "keep": "7d"}
            ],
        }
    )


def test_plan_apply_plan_is_clean(prefix: str) -> None:
    with connect("MIDSTATE_LIVE_API_KEY") as mw:
        first = make_plan(desired(prefix), mw)
        assert first.exit_code() == 2, first.changes
        apply_plan(first, mw, ProcessSecretSource(), print)
        second = make_plan(desired(prefix), mw)
        assert [c for c in second.changes if c.__class__.__name__ != "NotManaged"] == []


def test_lock_shows_a_problem_and_unlock_clears_it(prefix: str) -> None:
    with connect("MIDSTATE_LIVE_API_KEY") as mw:
        apply_plan(make_plan(desired(prefix), mw), mw, ProcessSecretSource(), print)
    with connect("MIDSTATE_LIVE_ADMIN_KEY") as admin:
        admin.job("pool.dataset.lock", prefix, {"force_umount": True})
    with connect("MIDSTATE_LIVE_API_KEY") as mw:
        locked = make_plan(desired(prefix), mw)
        assert any(isinstance(c, Problem) and "unlock" in c.message for c in locked.changes)
        assert prefix in unlock(prefix, desired(prefix), mw, ProcessSecretSource())
        assert make_plan(desired(prefix), mw).exit_code() in (0,)


def test_key_cannot_read_acme_tokens() -> None:
    with connect("MIDSTATE_LIVE_API_KEY") as mw, pytest.raises(MiddlewareError):
        mw.call("acme.dns.authenticator.query", [])
