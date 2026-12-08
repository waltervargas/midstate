# midstate

Declarative state for TrueNAS SCALE. Describe the state you want in YAML, see the plan, apply it.

```
$ midstate plan nas/
+ dataset tank/backups  encryption=true encryption_options={passphrase=<secret: pass show infra/nas/zfs/backups>} inherit_encryption=false
+ dataset tank/backups/timemachine  compression=LZ4 quota=2T recordsize=1M
~ dataset tank/media  quota: 1T -> 2T
! user tm-macmini  make the user by hand (midstate does not create users)
? dataset tank/old  not managed
2 to create, 1 to update, 1 problems, 1 not managed
```

**Status: alpha (0.1).** It manages datasets (properties, passphrase encryption, owner), SMB
shares, snapshot tasks and scrub tasks. The first use is a Time Machine target
(`examples/timemachine/`).

## Rules

- **It never deletes.** No dataset, share, task or user is removed. An object on the NAS that is
  not in the files shows as `? not managed`.
- **It never recreates.** A change that ZFS cannot make after creation (`share_type`,
  case sensitivity, encryption) is a problem, not a change.
- **Secrets stay out of the files and the output.** A secret is a reference:
  `{command: [pass, show, name]}` (run without a shell, first line of output) or `{env: NAME}`.
  `plan` never reads a secret. `apply` reads one only to create the object that needs it.
- **It does not make pools or users.** Make them in TrueNAS. midstate checks that they exist.

## Install and connect

```bash
pip install midstate       # or: uv tool install midstate
```

midstate uses the WebSocket API (`wss://<host>/api/current`) with an API key. TLS is always
verified: give `--ca-file` when the NAS has a certificate from a private CA.

Make a user and a group for midstate. In Credentials → Groups → Privileges, add a privilege for
that group with exactly these roles. Then make an API key for the user. (The role list on the user
form has only the built-in privileges; leave TrueNAS Access off there.)

`DATASET_WRITE`, `FILESYSTEM_ATTRS_WRITE`, `SHARING_SMB_WRITE`, `SNAPSHOT_TASK_WRITE`,
`POOL_SCRUB_WRITE`, `POOL_READ`, `ACCOUNT_READ`

Do not use `FULL_ADMIN`, `SHARING_ADMIN` or `READONLY_ADMIN`: they can read secrets of other
features, for example ACME DNS tokens.

```bash
export MIDSTATE_HOST=nas.example.org
midstate --api-key-command 'pass show nas/midstate-api-key' --ca-file root_ca.crt plan nas/
midstate --api-key-command 'pass show nas/midstate-api-key' --ca-file root_ca.crt apply nas/
midstate --api-key-command 'pass show nas/midstate-api-key' --ca-file root_ca.crt unlock nas/ tank/backups
```

`MIDSTATE_API_KEY` is the other way to give the key.

A `TIMEMACHINE_SHARE` needs the Apple SMB2/3 extensions on (Services → SMB → Advanced).

| Command | Exit 0 | Exit 1 | Exit 2 |
|---|---|---|---|
| `plan DIR` | no changes | an error or a problem | changes |
| `apply DIR [--yes]` | applied, or no changes | an error, a problem, or not confirmed | — |
| `unlock DIR DATASET` | unlocked | an error | — |

`apply` asks for confirmation on a terminal. Without a terminal it needs `--yes`.

## The files

midstate reads every `*.yaml` in a directory and joins the lists. Keys: `datasets`,
`smb_shares`, `users`, `snapshot_tasks`, `scrub_tasks`. See `examples/timemachine/`. Sizes are
binary: `2T` = `2TiB` = `2TB`.

## Design

- [`docs/adr/0001-transport.md`](docs/adr/0001-transport.md): WebSocket with an API key, and why.
- [`docs/superpowers/specs/2026-12-07-first-release-design.md`](docs/superpowers/specs/2026-12-07-first-release-design.md): the design of 0.1.

The core (model, plan, apply) uses two ports: `Middleware` and `SecretSource`. The WebSocket
API and the secret commands are adapters. An Ansible collection can use the same core later.

## Development

```bash
uv sync
uv run pytest            # live tests against a TrueNAS VM: docs/live-tests.md
uv run ruff check . && uv run ruff format --check .
uv run mypy
```

## Licence

MIT. TrueNAS is a trademark of iXsystems, Inc. This project is not affiliated with iXsystems.
