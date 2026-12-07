"""The two ports of the core. Adapters implement them; the core uses nothing else."""

from __future__ import annotations

from typing import Any, Protocol

from midstate.model import SecretRef


class MiddlewareError(Exception):
    """A call to the TrueNAS middleware failed. It never holds the call's parameters."""

    def __init__(self, method: str, message: str) -> None:
        super().__init__(f"{method}: {message}")
        self.method = method
        self.message = message


class Middleware(Protocol):
    def call(self, method: str, *params: object) -> Any:
        """Call a method and return its result."""

    def job(self, method: str, *params: object) -> Any:
        """Call a job method, wait for the job, and return its result."""


class SecretError(Exception):
    """A secret could not be read. The message names the reference, never a value."""


class SecretSource(Protocol):
    def get(self, ref: SecretRef) -> str:
        """Return the secret value for the reference."""
