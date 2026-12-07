"""Plan output, one line per change. A secret shows as its reference, never its value."""

from __future__ import annotations

import shlex
from typing import Any

from midstate.model import CommandSecret, EnvSecret
from midstate.plan import Create, NotManaged, Plan, Problem, Update, human_size

SIZE_KEYS = {"quota", "timemachine_quota", "recordsize"}


def fmt(value: Any, key: str = "") -> str:
    if isinstance(value, CommandSecret):
        return f"<secret: {shlex.join(value.command)}>"
    if isinstance(value, EnvSecret):
        return f"<secret: env {value.env}>"
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, int) and key in SIZE_KEYS:
        return human_size(value)
    if value is None:
        return "none"
    if isinstance(value, dict):
        return "{" + " ".join(f"{k}={fmt(v, k)}" for k, v in sorted(value.items())) + "}"
    return str(value)


def _details(change: Create) -> str:
    own = {change.name, f"/mnt/{change.name}"}
    parts = [
        f"{k}={fmt(v, k)}"
        for k, v in sorted(change.payload.items())
        if k not in ("name", "type") and v != {} and not (isinstance(v, str) and v in own)
    ]
    return "  " + " ".join(parts) if parts else ""


def render_plan(plan: Plan) -> list[str]:
    lines: list[str] = []
    counts = {"create": 0, "update": 0, "problem": 0, "not managed": 0}
    for c in plan.changes:
        if isinstance(c, Create):
            counts["create"] += 1
            lines.append(f"+ {c.kind} {c.name}{_details(c)}")
        elif isinstance(c, Update):
            counts["update"] += 1
            fields = ", ".join(f"{k}: {fmt(a, k)} -> {fmt(b, k)}" for k, (a, b) in c.fields.items())
            lines.append(f"~ {c.kind} {c.name}  {fields}")
        elif isinstance(c, Problem):
            counts["problem"] += 1
            lines.append(f"! {c.kind} {c.name}  {c.message}")
        elif isinstance(c, NotManaged):
            counts["not managed"] += 1
            lines.append(f"? {c.kind} {c.name}  not managed")
    lines.append(
        f"{counts['create']} to create, {counts['update']} to update, "
        f"{counts['problem']} problems, {counts['not managed']} not managed"
    )
    return lines
