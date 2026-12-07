# midstate 0.1: the backup target

**Date:** 2026-12-07
**Size:** a project. A new package core, one adapter, a command line, and the first live use.

## Intent

The home NAS (TrueNAS SCALE 25.10.8, `nas.home.walter.bio`) has the pools `fast` and `tank`
(made by hand on 2026-12-07), and nothing else. Its first job is
to be the backup target of the home. midstate 0.1 is the tool that makes the NAS ready for that
job from files in git, instead of clicks in the UI or inline scripts. It follows ADR-0004 of the
`infra` repository: "API over clicks", idempotent, with a plan before each change.

The first real data is **Time Machine from the Mac mini**. The other backup sources (the `pass`
store, the Forgejo export, the home directories of x390 and nova) go through restic to S3, and
S3 is phase 4. They are not in 0.1.

Success: on the NAS with its two pools, `midstate plan` shows the datasets, tasks and share;
`midstate apply` makes them; a second `apply` changes nothing; the Mac mini makes a Time Machine
backup to the NAS.

## Goals

- Typed desired state in YAML, validated before any call to the NAS.
- `plan` shows each difference. `apply` makes only those changes, in dependency order.
- Pools are not created by midstate. Walter made `fast` and `tank` once, by hand, on 2026-12-07
  (`infra/nas/truenas/create-pools.sh`). midstate expects them.
- `unlock` for the passphrase datasets after a reboot.
- `plan` reports a locked dataset as a problem.
- The core does not know about Ansible, WebSocket or SSH (ports and adapters).

## Non-goals (0.1)

- Apps, S3, Postgres, iSCSI, NFS, replication, cloud sync, SMART tasks.
- The Ansible collection. It comes after the command line, on the same core.
- The SSH-`midclt` adapter. The port allows it; 0.1 ships the WebSocket adapter only.
- Key-file datasets (`generate_key`). 0.1 uses only passphrase encryption.

## Anti-goals

- **midstate never destroys or detaches.** It never calls `pool.export`, `pool.dataset.delete`,
  `zpool attach` or a delete of a share, task or user. An object that is on the NAS but not in
  the files is shown in `plan` as "not managed" and left alone.
- **No secret in output, logs, error text or exceptions.** Secrets are never in the YAML files.
- **No silent recreate.** A change to a field that ZFS or TrueNAS cannot change after creation
  (for example `encryption`, `casesensitivity`, the pool topology) stops the plan with an error.
  midstate does not delete and recreate.

## Constraints

- TrueNAS SCALE 25.10 or later. The JSON-RPC 2.0 API over WebSocket, `wss://<host>/api/current`.
  The REST API is deprecated and not used.
- Python 3.11 or later. MIT licence. Published on PyPI as `midstate`.
- TLS is verified. The CA is the system trust store or a file given with `--ca-file`
  (the home root, `step-ca/certs/root_ca.crt` in `infra`). There is no option to turn
  verification off.
- Facts checked on the NAS on 2026-12-07 (`core.get_methods`):
  - `pool.create` (`name`, `topology`, `encryption`, `encryption_options`), `pool.query`.
  - `pool.dataset.create|update|query|unlock|lock|encryption_summary`. Dataset fields include
    `recordsize`, `compression`, `atime`, `copies`, `quota`, `encryption`,
    `encryption_options{passphrase, pbkdf2iters, algorithm, generate_key, key}`,
    `inherit_encryption`, `casesensitivity`.
  - `pool.snapshottask.create|update|query`, `pool.scrub.create|update|query`.
  - `sharing.smb.create|update|query` with `purpose`. `TIMEMACHINE_SHARE` needs
    `aapl_extensions` in `smb.config`. Its options include `timemachine_quota`,
    `auto_dataset_creation`, `auto_snapshot`.
  - `smb.config`, `smb.update`, `service.update|start|query`.
  - `user.create|update|query` with `smb`, `password`, `password_disabled`.
  - `docker.status` is `UNCONFIGURED` (no apps pool). Not used in 0.1.
- Write-only fields: `password` of a user and `passphrase` of a dataset cannot be read back.
  midstate sets them at create time only and cannot detect drift in them.

## Approaches

| Approach | Trade-off | Outcome |
|---|---|---|
| 1. One class per object type, with a small shared diff helper | Clear early errors; per-type rules for quirks (size and `{value, parsed}` shapes, create-only fields). A new type is a class with tests. | **Chosen** |
| 2. One generic engine configured by tables (namespace, key, properties) | A new type is a table row. Mistakes surface late as API errors; quirks pile up as special cases in one engine. | Rejected: pools and encryption are the types where a silent mistake costs data |
| Ansible module first | Uses the tool of the rest of `infra`. Couples the core to Ansible. | Rejected: Walter asked for a core without Ansible |

Restic transport (decided in the conversation): **wait for S3** (phase 4). SFTP and an
append-only rest-server were considered and not chosen for now.

Apps (decided for later): TrueNAS 25.10 runs apps as Docker Compose. A later release manages an
app as "this Compose file", through `app.create` and `app.update` with
`custom_compose_config_string`. midstate does not run `docker` itself.

## Design

### Package layout

```
src/midstate/
  model.py      # desired-state types: Dataset, SnapshotTask, ScrubTask, SmbShare, User.
                # Validation only, no I/O.
  plan.py       # compare desired with actual -> Plan (ordered list of Change)
  apply.py      # execute a Plan through the port
  ports.py      # Middleware (call, job) and SecretSource (get)
  adapters/
    websocket.py   # JSON-RPC 2.0 over wss, API key login, job wait
    secrets.py     # CommandSecretSource (runs an argv, reads stdout), EnvSecretSource
  config.py     # load and validate YAML files into the model
  cli.py        # midstate plan | apply | unlock
```

### The port

```python
class Middleware(Protocol):
    def call(self, method: str, *params: object) -> object: ...
    def job(self, method: str, *params: object) -> object: ...   # waits for the job result

class SecretSource(Protocol):
    def get(self, ref: SecretRef) -> str: ...
```

The core uses only these. Tests use an in-memory fake `Middleware` that keeps state, the same
idea as the fake `midclt` in `infra/nas/acme/test-apply.sh`.

### Desired state, as Walter writes it

The files live in `infra/nas/truenas/`, as ADR-0004 planned. midstate reads every `*.yaml` in a
directory. A sketch, not the final schema:

```yaml
# datasets.yaml (the pools are not in the files; they exist)
datasets:
  - name: tank/backups
    encryption: {passphrase: {command: [pass, show, infra/nas/zfs/backups]}}
  - name: tank/backups/timemachine
    recordsize: 1M
    compression: lz4
    quota: 2T                          # all Macs together (ADR-0004)
  - name: tank/backups/timemachine/macmini
    share_type: SMB                    # create-only: case-insensitive, NFSv4 ACL
    quota: 1T                          # one Mac (ADR-0004)
    owner: {user: tm-macmini, group: tm-macmini}

# tasks.yaml
snapshot_tasks:
  - dataset: tank/backups
    recursive: true
    schedule: daily
    keep: 7d
scrub_tasks:
  - pool: tank
    every_days: 14
  - pool: fast
    every_days: 14

# shares.yaml (the SMB service and aapl_extensions are set by hand, see Rulings)
smb_shares:
  - name: timemachine-macmini
    path: tank/backups/timemachine/macmini
    purpose: TIMEMACHINE_SHARE        # auto_dataset_creation stays off
users:                               # expected, made by hand (see Rulings)
  - username: tm-macmini
    smb: true
```

Values in this sketch come from ADR-0004: `tank/backups/timemachine` 1M, lz4, quota 2T, 1 TB per
Mac, snapshots daily×7; scrub every 2 weeks; `tank/backups` passphrase key named `backups`. Each
pool root is not encrypted. Every dataset below it is.

A secret is a reference: `{command: [argv...]}` or `{env: NAME}`. midstate runs the command
without a shell and uses the first line of stdout.

### Plan and apply

- `plan` reads all objects, then prints one line per change: `+ create`, `~ update` with the old
  and new value of each field, `! problem` (locked dataset, missing disk, immutable field
  changed), `? not managed`. Exit code 0 for no changes, 2 for changes, 1 for errors or
  problems, like `terraform plan -detailed-exitcode`.
- `apply` makes the plan again, prints it, and executes it, in the order below. It refuses when
  the plan has a problem. It stops at the first error.
  Without `--yes` it asks for confirmation on a terminal and refuses without a terminal.
- Comparison is per type. Only fields that the YAML sets are compared. Sizes are compared in
  bytes. Create-only fields are not compared after creation, except the immutable ones, which
  are a problem when they differ.
- `plan` never reads a secret. `apply` reads a secret only when it creates the object that needs
  it.
- A dataset with `owner` gets that owner on its root directory (`filesystem.setperm`) after the
  user exists. Order in `apply`: SMB service config, users, datasets (parents first, then
  ownership), shares, snapshot tasks, scrub tasks.
- `apply` never creates pools. A missing pool is a problem.

### unlock

`midstate unlock tank/backups` reads the passphrase from the dataset's secret reference and
calls `pool.dataset.unlock`. It prints the datasets that are now unlocked. `plan` shows a
locked dataset as `! locked: run midstate unlock <name>`.

### Connection

`--host` (default from `MIDSTATE_HOST`), the API key from a secret reference
(`--api-key-command` or `MIDSTATE_API_KEY`), `--ca-file`. The API key belongs to a TrueNAS user
with the narrowest roles that allow 0.1's methods, not FULL_ADMIN: with FULL_ADMIN it could read
the Cloudflare token in clear text (infra ADR-0005).

## Calls I made (not discussed)

- **One dataset and one share per Mac**, under `tank/backups/timemachine`, with
  `auto_dataset_creation` off. A per-Mac quota is a dataset quota, so it works on every macOS,
  and no dataset appears that midstate did not make. (Builder check.)
- **SMB datasets are made with `share_type: SMB`** (immutable `casesensitivity`, NFSv4 ACL) and
  get an `owner`. 0.1 has no full ACL editing. (Builder check.)
- **Live tests run against a throwaway TrueNAS 25.10 VM** in QEMU on the workstation, not against
  the NAS. The NAS keeps backups, and midstate never deletes. The VM also answers the role and
  quirk questions before the core is built: the plan starts with that spike. (Builder check.)
- **Releases go to PyPI through GitHub Actions with Trusted Publishing**, on a version tag. Walter
  sets up the pending publisher on PyPI once; then the token `pass infra/python/pypi` can be
  revoked. (Builder check.)
- Pydantic v2 for the model (clear validation errors from YAML), PyYAML to read, `websockets`
  for the adapter, `argparse` for the command line. No other runtime dependency.
- An own small JSON-RPC client, because `truenas_api_client` is not on PyPI.
- Exit codes like `terraform plan -detailed-exitcode`.
- "Not managed" objects are reported, never deleted; there is no prune in 0.1.
- The ADR-0001 of midstate records the transport trade-offs (WebSocket with an API key, SSH
  with `midclt`), as agreed earlier. An ADR in `infra` records that NAS config moves to
  midstate (Python): ADR-0004 rule 5 asks for Go when a tool touches files or databases, and
  midstate touches only the TrueNAS API.

## Rollout (in `infra`, after the package works)

1. Done 2026-12-07: the long SMART test was aborted by decision, and the pools exist.
2. By hand: a privilege with the roles below and an API key for midstate in `pass`; the user
   `tm-macmini` with SMB; the SMB service and `aapl_extensions`; the passphrase in `pass`.
3. `midstate plan`, review, `midstate apply`, then `apply` again: no changes.
4. On the Mac mini: Time Machine to `smb://nas.home.walter.bio/timemachine-macmini`, first backup.

## Left to the builder

- The exact YAML schema and field names, inside the rules above.
- How the adapter waits for jobs (poll `core.get_jobs` or subscribe).
- Test structure, beyond: the core is tested against the fake `Middleware`; the adapter has a
  test against a local fake JSON-RPC server; an opt-in test against a real NAS is marked and
  skipped by default.

## Rulings 2026-12-07 (from the roles in `core.get_methods`)

- **The API key's roles:** `DATASET_WRITE`, `FILESYSTEM_ATTRS_WRITE`, `SHARING_SMB_WRITE`,
  `SNAPSHOT_TASK_WRITE`, `POOL_SCRUB_WRITE`, `POOL_READ`, `ACCOUNT_READ`. Not `SHARING_ADMIN`
  or `READONLY_ADMIN`: both may call `acme.dns.authenticator.query`, which returns the
  Cloudflare token.
- **Users are expected, not created.** A key with `ACCOUNT_WRITE` can make an admin. `plan`
  reports a missing user as a problem.
- **The SMB service and `aapl_extensions` are set by hand.** `service.update` needs a role that
  can also stop SSH.
- **The live-test VM comes last**, for opt-in tests. The roles and shapes were read from the
  NAS.
- **Pools are not in the files.** A dataset whose pool does not exist is a problem.
