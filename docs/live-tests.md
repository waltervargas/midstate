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

1. Make the pool `tank` on the 20 GB disk. QEMU disks have no serial number, so TrueNAS warns
   about non-unique serials. Ignore the warning, or add `,serial=vmdata01` to the `-drive`.
2. Make the user `tm-live` with SMB on.
3. Make the user `midstate`, with SMB off and **TrueNAS Access off**. The role list on the user
   form has only the built-in privileges (Full, Sharing, Readonly Admin). Do not use them:
   Sharing Admin and Readonly Admin can read the ACME DNS tokens.
4. Credentials → Groups → Privileges → Add: name `midstate`, local group `midstate`, roles
   `DATASET_WRITE`, `FILESYSTEM_ATTRS_WRITE`, `SHARING_SMB_WRITE`, `SNAPSHOT_TASK_WRITE`,
   `POOL_SCRUB_WRITE`, `POOL_READ`, `ACCOUNT_READ`. The user gets these roles through its group.
5. System → Services → SMB → Advanced: turn on **Enable Apple SMB2/3 Protocol Extensions**
   (`aapl_extensions`). A Time Machine share cannot be made without it.
6. Make an API key for `midstate`, and one for `truenas_admin`. The teardown uses the admin key.
7. Save the certificate the VM serves. The default one is self-signed for `localhost`, so it is
   its own trust anchor:

   ```bash
   echo | openssl s_client -connect localhost:8443 2>/dev/null | openssl x509 > ~/vm/truenas/vm-ca.pem
   ```

## 3. Run

```bash
export MIDSTATE_LIVE_HOST=localhost:8443
export MIDSTATE_LIVE_CA_FILE=~/vm/truenas/vm-ca.pem
export MIDSTATE_LIVE_API_KEY=$(pass show nas/vm/midstate-api-key)
export MIDSTATE_LIVE_ADMIN_KEY=$(pass show nas/vm/admin-api-key)   # for the teardown
uv run pytest -m live -q
```

A difference between the VM and `tests/fake_nas.py` is a bug in the fake: write a unit test that
fails, fix the fake, then the code.
