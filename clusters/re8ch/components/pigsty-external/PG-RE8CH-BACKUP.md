# pg-re8ch scheduled backups

`host/` holds the systemd units that run pgBackRest for pg-re8ch. They replace
the postgres crontab entry that called a helper script under `/pg/bin`. That
path moves with the data directory; these units call `/usr/bin/pgbackrest`.

| Unit | Runs (UTC) | Does |
| --- | --- | --- |
| `re8ch-postgres-backup-full.timer` | Sunday 01:00 | full backup |
| `re8ch-postgres-backup-diff.timer` | Monday to Saturday 01:00 | differential backup |

Backups run online. They need no restart of PostgreSQL or Patroni. A full
backup requests an immediate checkpoint, so expect a short rise in disk writes.
A failed run is retried twice, ten minutes apart, and then stays `failed`.

## Retention

The units keep four full backups with their differentials and WAL, which gives
three to four weeks of point-in-time recovery. The option is set on the command
line and overrides `repo1-retention-full` in `/etc/pgbackrest/pgbackrest.conf`.
A backup started by hand without `--repo1-retention-full=4` uses the value in
that file and can expire more than the schedule would.

Every successful run also expires backups beyond the limit. Older full backups
are therefore removed once four newer or equal ones exist. Add
`--no-expire-auto` to a manual run that must not remove anything.

## Install

Production change: needs the owner's approval first. Merging this file installs
nothing. Run on the pg-re8ch host from a checkout of the merged commit:

```sh
cd clusters/re8ch/components/pigsty-external/host
sudo install -o root -g root -m 0644 re8ch-postgres-backup@.service \
  re8ch-postgres-backup-full.timer re8ch-postgres-backup-diff.timer \
  /etc/systemd/system/
sudo systemd-analyze verify /etc/systemd/system/re8ch-postgres-backup-*.timer
sudo systemctl daemon-reload

# First backup, by hand, removing nothing.
sudo -u postgres pgbackrest --stanza=pg-re8ch --type=full \
  --repo1-retention-full=4 --no-expire-auto backup
sudo -u postgres pgbackrest --stanza=pg-re8ch info

# Then the schedule, and only then retire the old crontab entry.
sudo systemctl enable --now re8ch-postgres-backup-full.timer \
  re8ch-postgres-backup-diff.timer
sudo -u postgres crontab -l | sudo tee /root/postgres-crontab.before-backup-timers
sudo -u postgres crontab -l | grep -v '/pg/bin/pg-backup' | sudo -u postgres crontab -
systemctl list-timers 're8ch-postgres-backup-*'
```

## Restore drill

A backup counts as usable only after a restore. The drill restores into a new
directory, never touches `/pg/data`, listens on no network port and stays
read-only. It needs free space of about the database size.

```sh
DRILL=/data/pigsty/restore-drill
sudo install -d -o postgres -g postgres -m 0700 "$DRILL" "$DRILL/data" "$DRILL/run"
sudo -u postgres pgbackrest --stanza=pg-re8ch --pg1-path="$DRILL/data" \
  --archive-mode=off --type=immediate --target-action=pause --process-max=2 restore

# max_* must not be lower than on the primary, or recovery stops.
# No preloaded libraries, so no extension background worker can start.
sudo -u postgres /usr/pgsql/bin/pg_ctl -D "$DRILL/data" -w -t 600 -l "$DRILL/run/log" start -o "\
  -p 5599 -c listen_addresses='' -c unix_socket_directories='$DRILL/run' \
  -c shared_preload_libraries='' -c shared_buffers=1GB -c hot_standby=on \
  -c max_connections=500 -c max_worker_processes=96 -c max_wal_senders=50 \
  -c max_prepared_transactions=0 -c max_locks_per_transaction=500"

sudo -u postgres psql -h "$DRILL/run" -p 5599 -Xc \
  "select pg_is_in_recovery(), datname, pg_size_pretty(pg_database_size(datname)) from pg_database"

sudo -u postgres /usr/pgsql/bin/pg_ctl -D "$DRILL/data" -m fast stop
```

Compare the database list and a few row counts with the primary, record the
duration, then remove only the drill directory.

## Roll back

```sh
sudo systemctl disable --now re8ch-postgres-backup-full.timer re8ch-postgres-backup-diff.timer
sudo rm /etc/systemd/system/re8ch-postgres-backup@.service \
  /etc/systemd/system/re8ch-postgres-backup-full.timer \
  /etc/systemd/system/re8ch-postgres-backup-diff.timer
sudo systemctl daemon-reload
```

Finished backups stay in the repository. Restoring the old crontab entry does
not restore a working schedule, because the script it calls is not installed.

## Not covered

The repository shares a volume with the database. These units protect against
mistakes and corruption, not against loss of the volume or the host. A copy
outside the host is a separate change.
