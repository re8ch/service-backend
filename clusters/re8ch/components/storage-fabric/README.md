# RE8CH storage fabric

## Cluster authority

The Kubernetes API authority is the stable VIP `10.250.0.1:6443`; A1 is its
sole active K3s server. B1 is a K3s agent/manual DR standby and the sole Ceph
coordinator. R640 remains a worker/API relay and the single-copy CephFS/RBD
capacity host. Before any storage mutation, verify VIP `/readyz`, node
readiness, Rook/Ceph health and an approved tenant-independent smoke endpoint.

This chart inventories visible Alibaba OSS and Tencent COS buckets and can
install the rclone CSI driver. It keeps object stores parallel to CephFS:
CephFS provides shared POSIX storage, while object mounts provide assets,
models, backups, archives, and node-cached datasets.

The chart never contains cloud credentials. Create provider-specific Secrets
out of band with least privilege and reference them through `providers`.
Deleting a generated PVC or PV must not delete bucket data; all generated PVs
use `Retain`.

Multiple PVCs may reference one bucket when they use distinct prefixes. Treat
multiple writable mounts of the same prefix as unsupported because independent
rclone VFS caches do not provide coherent distributed locking.

## Managed local datasets and fallback

When `managedDatasets.enabled=true`, the chart creates one CephFS PVC and one
additive synchronization CronJob per R640 dataset. R640-backed Ceph pools are
intentionally single-copy and unavailable while the host is down. Ceph MON,
MGR and MDS are also intentionally single-instance on B1; neither layer is HA.

The current data placement is:

- `/srv/nas/shared` is a CephFS primary; a systemd timer mirrors it to the
  private ext4 bind mount `/srv/nas-local-fallback`.
- Pigsty live PostgreSQL data uses the host-mapped `r640-rbd/pigsty-r640` image;
  pgBackRest repositories and logical dumps are mirrored into managed CephFS.
- Neo4j live data PVCs use `rbd-r640`; the released local-path PVs are retained
  during the rollback window, and logical Cypher exports are mirrored to CephFS.
- model assets are mirrored into the managed R640 CephFS data pool.

R640 installs `systemd/re8ch-postgres-stack-start` and its service/timer. The
timer retries after boot until Ceph can map and mount the dedicated RBD; it
never promotes either `nofailover` replica. Patroni starts only after the
expected `PG_VERSION` exists on the mounted filesystem.

`re8ch-postgres-backup.timer` takes a full pgBackRest backup every day at 01:00
UTC and keeps the last seven. It replaces the Pigsty crontab entry, whose
`/pg/bin/pg-backup` script is not on this host. The repository is
`/pg/backup` on the same RBD image as the live data, so it does not protect
against losing that disk. `sync-pigsty-archives` mirrors
`/srv/nas/fallback/pigsty`, not this repository.

Fallback is deliberately one-way and single-writer. It is a recovery copy, not
an automatic dual-writer failover. Install the units in `systemd/` on R640;
`re8ch-nas-fallback-bind.service` makes the local view private before the CephFS
primary mount, preventing mount propagation from hiding the fallback copy.

The upstream rclone CSI chart is vendored at version 0.5.0. Object PVs default
to rclone's `mount2` backend so the privileged node plugin can use a direct
mount path and avoid Ubuntu 26's host-side `fusermount3` AppArmor denial. The
node-side `rclone` container also has a scoped unconfined setting; the host
AppArmor profile remains enabled.

Ubuntu 26 additionally confines the setuid `fusermount3` helper independently
of the container. On r640, install `host-apparmor/r640-fusermount3` as
`/etc/apparmor.d/local/fusermount3` and reload `/etc/apparmor.d/fusermount3`.
The rule admits only `fuse.rclone` mounts below rclone CSI PV paths; it does not
disable the distro profile.

Render without installing the CSI dependency:

```sh
helm template storage-fabric . --namespace storage-fabric
```

Enable the dependency only after its images are available on eligible nodes:

```sh
helm dependency build
helm upgrade --install storage-fabric . --namespace storage-fabric \
  --create-namespace --set rcloneCsi.enabled=true
```

`values-probe.yaml` creates two isolated prefixes in the selected OSS bucket
and two in the selected COS bucket. They intentionally share credentials but
not writable paths, which exercises the supported same-bucket/multiple-PVC
case without relying on cross-mount VFS cache coherence.
