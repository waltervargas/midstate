# midstate

Declarative state for TrueNAS SCALE. Describe the state you want, see the plan, apply it.

> **Status: planning.** Version 0.0.1 holds the name. It has no features yet.

## Intent

- A core library with no dependency on Ansible. It compares the desired state with the
  state of the NAS and makes a plan. Then it applies the plan.
- Ports and adapters. The core talks to TrueNAS through one port. The first adapters are the
  WebSocket JSON-RPC API with an API key, and `midclt` over SSH.
- Front ends on top of the core: an Ansible collection, `waltervargas.midstate`, and a
  command line, `midstate plan` and `midstate apply`.
- The minimum TrueNAS version is SCALE 25.10.

## Development

```bash
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run mypy
```

## Licence

MIT. TrueNAS is a trademark of iXsystems, Inc. This project is not affiliated with
iXsystems.
