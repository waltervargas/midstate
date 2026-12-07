"""Secrets from a command (for example `pass show ...`) or an environment variable."""

from __future__ import annotations

import os
import shlex
import subprocess

from midstate.model import CommandSecret, EnvSecret, SecretRef
from midstate.ports import SecretError


class ProcessSecretSource:
    def get(self, ref: SecretRef) -> str:
        if isinstance(ref, EnvSecret):
            value = os.environ.get(ref.env, "")
            if not value:
                raise SecretError(f"environment variable {ref.env} is not set or empty")
            return value
        return _run(ref)


def _run(ref: CommandSecret) -> str:
    shown = shlex.join(ref.command)
    try:
        done = subprocess.run(ref.command, capture_output=True, text=True, check=False)
    except OSError as err:
        raise SecretError(f"secret command {shown!r} did not start: {err.strerror}") from None
    if done.returncode != 0:
        raise SecretError(f"secret command {shown!r} failed with exit {done.returncode}")
    first = done.stdout.split("\n", 1)[0]
    if not first:
        raise SecretError(f"secret command {shown!r} printed nothing")
    return first
