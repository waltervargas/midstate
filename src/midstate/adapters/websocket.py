"""The TrueNAS JSON-RPC 2.0 API over WebSocket, with an API key. TLS is always verified."""

from __future__ import annotations

import json
import ssl
import time
from contextlib import ExitStack
from pathlib import Path
from types import TracebackType
from typing import Any

from websockets.exceptions import WebSocketException
from websockets.sync.client import ClientConnection, connect

from midstate.ports import MiddlewareError

MAX_MESSAGE = 64 * 2**20  # a dataset query of a large NAS can pass the 1 MiB default


def make_ssl_context(ca_file: Path | None) -> ssl.SSLContext:
    """A context that checks the certificate and the host name. There is no way to turn it off."""
    return ssl.create_default_context(cafile=str(ca_file) if ca_file else None)


class WebSocketMiddleware:
    def __init__(
        self,
        host: str,
        api_key: str,
        ssl_context: ssl.SSLContext,
        timeout: float = 600.0,
        poll: float = 0.5,
    ) -> None:
        self._url = f"wss://{host}/api/current"
        self._api_key = api_key
        self._ssl = ssl_context
        self._timeout = timeout
        self._poll = poll
        self._ws: ClientConnection | None = None
        self._stack = ExitStack()
        self._next_id = 0

    def __enter__(self) -> WebSocketMiddleware:
        try:
            self._ws = self._stack.enter_context(
                connect(self._url, ssl=self._ssl, open_timeout=30, max_size=MAX_MESSAGE)
            )
        except ssl.SSLCertVerificationError as err:
            raise MiddlewareError(
                "connect", f"certificate of {self._url} not trusted: {err.verify_message}"
            ) from None
        except (OSError, WebSocketException) as err:
            raise MiddlewareError("connect", f"cannot connect to {self._url}: {err}") from None
        if self.call("auth.login_with_api_key", self._api_key) is not True:
            self.close()
            raise MiddlewareError("auth.login_with_api_key", "login refused")
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._ws = None
        self._stack.close()

    def call(self, method: str, *params: object) -> Any:
        if self._ws is None:
            raise MiddlewareError(method, "not connected")
        self._next_id += 1
        request_id = self._next_id
        self._ws.send(
            json.dumps(
                {"jsonrpc": "2.0", "id": request_id, "method": method, "params": list(params)}
            )
        )
        deadline = time.monotonic() + self._timeout
        while True:
            try:
                raw = self._ws.recv(timeout=max(0.0, deadline - time.monotonic()))
            except TimeoutError:
                raise MiddlewareError(method, "no answer in time") from None
            except WebSocketException as err:
                raise MiddlewareError(method, f"connection lost: {err}") from None
            reply = json.loads(raw)
            if reply.get("id") != request_id:
                continue  # a notification or an answer to another request
            if "error" in reply and reply["error"] is not None:
                raise MiddlewareError(method, _error_text(reply["error"]))
            return reply.get("result")

    def job(self, method: str, *params: object) -> Any:
        job_id = self.call(method, *params)
        deadline = time.monotonic() + self._timeout
        while time.monotonic() < deadline:
            (job,) = self.call("core.get_jobs", [["id", "=", job_id]])
            if job["state"] == "SUCCESS":
                return job.get("result")
            if job["state"] in ("FAILED", "ABORTED"):
                raise MiddlewareError(
                    method, f"job {job_id} {job['state'].lower()}: {job.get('error')}"
                )
            time.sleep(self._poll)
        raise MiddlewareError(method, f"job {job_id} did not end in {self._timeout:.0f} s")


def _error_text(error: dict[str, Any]) -> str:
    """The message of a JSON-RPC error. TrueNAS puts the useful text in data.reason."""
    data = error.get("data") or {}
    reason = data.get("reason") if isinstance(data, dict) else None
    return str(reason or error.get("message") or "unknown error")
