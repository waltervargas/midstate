import json
import ssl
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import trustme
from websockets.sync.server import ServerConnection, serve

from midstate.adapters.websocket import WebSocketMiddleware, make_ssl_context
from midstate.ports import MiddlewareError

KEY = "1-goodkey"
PASSPHRASE = "never-echo-me"


def handler(ws: ServerConnection) -> None:
    polls: dict[int, int] = {}
    for raw in ws:
        req = json.loads(raw)
        method, params, rid = req["method"], req.get("params", []), req["id"]
        assert req["jsonrpc"] == "2.0"
        reply: dict[str, Any] = {"jsonrpc": "2.0", "id": rid}
        if method == "auth.login_with_api_key":
            reply["result"] = params == [KEY]
        elif method == "pool.query":
            ws.send(json.dumps({"jsonrpc": "2.0", "method": "collection_update", "params": {}}))
            reply["result"] = [{"id": 1, "name": "tank"}]
        elif method == "pool.dataset.create":
            reply["error"] = {
                "code": -32001,
                "message": "Method call error",
                "data": {"reason": "[EINVAL] pool.dataset.create.name: already exists"},
            }
        elif method in ("filesystem.setperm", "fail.job"):
            reply["result"] = 7 if method == "filesystem.setperm" else 8
        elif method == "core.get_jobs":
            job_id = params[0][0][2]
            polls[job_id] = polls.get(job_id, 0) + 1
            if polls[job_id] < 2:
                state = {"id": job_id, "state": "RUNNING", "result": None, "error": None}
            elif job_id == 7:
                state = {"id": job_id, "state": "SUCCESS", "result": {"ok": True}, "error": None}
            else:
                state = {"id": job_id, "state": "FAILED", "result": None, "error": "boom"}
            reply["result"] = [state]
        else:
            reply["error"] = {"code": -32601, "message": "Method not found"}
        ws.send(json.dumps(reply))


@pytest.fixture(scope="module")
def ca() -> trustme.CA:
    return trustme.CA()


@pytest.fixture(scope="module")
def server(ca: trustme.CA) -> Iterator[str]:
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ca.issue_cert("localhost").configure_cert(ctx)
    with serve(handler, "localhost", 0, ssl=ctx) as srv:
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        yield f"localhost:{srv.socket.getsockname()[1]}"
        srv.shutdown()


@pytest.fixture
def ca_file(ca: trustme.CA, tmp_path: Path) -> Path:
    path = tmp_path / "ca.pem"
    ca.cert_pem.write_to_path(str(path))
    return path


def test_login_then_call_returns_result(server: str, ca_file: Path) -> None:
    with WebSocketMiddleware(server, KEY, make_ssl_context(ca_file)) as mw:
        assert mw.call("pool.query", []) == [{"id": 1, "name": "tank"}]


def test_wrong_key_is_refused(server: str, ca_file: Path) -> None:
    with (
        pytest.raises(MiddlewareError, match="login refused") as err,
        WebSocketMiddleware(server, "1-badkey", make_ssl_context(ca_file)),
    ):
        pass
    assert "badkey" not in str(err.value)


def test_error_message_has_no_params(server: str, ca_file: Path) -> None:
    with (
        WebSocketMiddleware(server, KEY, make_ssl_context(ca_file)) as mw,
        pytest.raises(MiddlewareError, match="already exists") as err,
    ):
        mw.call(
            "pool.dataset.create",
            {"name": "tank/a", "encryption_options": {"passphrase": PASSPHRASE}},
        )
    assert PASSPHRASE not in str(err.value)
    assert err.value.method == "pool.dataset.create"


def test_job_waits_for_success(server: str, ca_file: Path) -> None:
    with WebSocketMiddleware(server, KEY, make_ssl_context(ca_file), poll=0.01) as mw:
        assert mw.job("filesystem.setperm", {"path": "/mnt/tank/a"}) == {"ok": True}


def test_job_failure_raises(server: str, ca_file: Path) -> None:
    with (
        WebSocketMiddleware(server, KEY, make_ssl_context(ca_file), poll=0.01) as mw,
        pytest.raises(MiddlewareError, match="boom"),
    ):
        mw.job("fail.job")


def test_untrusted_certificate_fails(server: str) -> None:
    with (
        pytest.raises(MiddlewareError, match="certificate"),
        WebSocketMiddleware(server, KEY, make_ssl_context(None)),
    ):
        pass
