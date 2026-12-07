# Live tests against a TrueNAS VM

The unit tests use a fake NAS. The live tests check that the fake matches a real TrueNAS: the
answer shapes, the roles of the API key, and the Time Machine share options. Run them against a
**throwaway VM**, never against a NAS with data: the teardown deletes the test datasets.

## 1. The VM (QEMU on Linux)

```bash
mkdir -p ~/vm/truenas && cd ~/vm/truenas
qemu-img create -f qcow2 boot.qcow2 32G
qemu-img create -f qcow2 data.qcow2 20G
qemu-system-x86_64 -enable-kvm -m 8G -smp 2 -cpu host \
  -drive file=boot.qcow2,if=virtio -drive file=data.qcow2,if=virtio \
  -cdrom TrueNAS-SCALE-25.10.iso -boot d \
  -nic user,model=virtio,hostfwd=tcp::8443-:443
```

Install TrueNAS on the 32 GB disk with the console installer. Then start without `-cdrom` and
`-boot d`.

## 2. In the VM web UI (https://localhost:8443)

1. Make the pool `tank` on the 20 GB disk.
2. Make the user `tm-live` with SMB on.
3. Credentials → Groups: make a group `midstate`, and a privilege for it with the roles
   `DATASET_WRITE`, `FILESYSTEM_ATTRS_WRITE`, `SHARING_SMB_WRITE`, `SNAPSHOT_TASK_WRITE`,
   `POOL_SCRUB_WRITE`, `POOL_READ`, `ACCOUNT_READ`.
4. Make a user `midstate` in that group, and an API key for it.
5. Make an API key for `truenas_admin` too. The teardown uses it.
6. Save the VM's UI certificate (or your CA) as `vm-ca.pem`. With the default self-signed
   certificate, give the VM UI a certificate for `localhost` first: TLS is always verified.

## 3. Run

```bash
export MIDSTATE_LIVE_HOST=localhost:8443
export MIDSTATE_LIVE_CA_FILE=~/vm/truenas/vm-ca.pem
export MIDSTATE_LIVE_API_KEY=...      # the midstate key
export MIDSTATE_LIVE_ADMIN_KEY=...    # the admin key, for the teardown
uv run pytest -m live -q
```

A difference between the VM and `tests/fake_nas.py` is a bug in the fake: write a unit test that
fails, fix the fake, then the code.
