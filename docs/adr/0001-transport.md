# ADR-0001: How midstate talks to TrueNAS

**Status:** Accepted, 2026-12-07

## Context

midstate changes a TrueNAS SCALE NAS through its middleware API. TrueNAS 25.04 deprecated the
REST API. Two ways reach the JSON-RPC API: a WebSocket with an API key, and `midclt` on the NAS
over SSH. The core of midstate uses one port, `Middleware` (`call`, `job`). Each way is an
adapter of that port.

## Options

| | A. WebSocket JSON-RPC, API key | B. SSH, then `midclt call` on the NAS |
|---|---|---|
| Authentication | An API key of a user with a narrow privilege (roles) | An SSH key of a NAS user; `midclt` runs as that user |
| Least privilege | Yes: the roles of the key's privilege limit every call | Weak: the SSH user can do what its shell can do |
| Secrets in a call | In the JSON-RPC message, inside TLS | On the command line of `midclt` on the NAS (visible in `ps`) until TrueNAS 26.0 adds a stdin payload |
| TLS | Verified against the system store or `--ca-file` | SSH host key |
| Jobs | Poll `core.get_jobs` | `midclt call -j` waits |
| Dependencies | `websockets` | an SSH client; nothing on the NAS |
| Hardware keys | The API key is a file or a `pass` entry | Works with a FIDO SSH key (YubiKey), one touch per connection |
| Firewall | HTTPS port only | SSH port |

## Decision

0.1 ships adapter A. It allows a narrow key, and it carries secrets inside TLS. Adapter B can
come later for hosts that have SSH and no API key. On TrueNAS older than 26.0, B refuses any
call that holds a secret.

## Consequences

- Each user of midstate makes a privilege with the roles that midstate needs, and an API key
  for it. The README lists the roles.
- The broad roles `SHARING_ADMIN` and `READONLY_ADMIN` are not enough reason to skip this:
  both may read secrets of other features (for example ACME DNS tokens).
