"""The pg-re8ch schedule must not depend on a file that moves with the data."""
import re
from pathlib import Path

COMPONENT = Path(__file__).resolve().parents[1] / "clusters/re8ch/components/pigsty-external"
HOST = COMPONENT / "host"
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def value(name: str, key: str) -> str:
    [found] = re.findall(rf"^{key}=(.*)$", (HOST / name).read_text(), re.M)
    return found


def days(calendar: str) -> set[str]:
    first, _, last = calendar.split()[0].partition("..")
    return set(DAYS[DAYS.index(first):DAYS.index(last or first) + 1])


def test_service_runs_the_packaged_binary_as_the_database_owner():
    command = value("re8ch-postgres-backup@.service", "ExecStart").split()
    assert command[0] == "/usr/bin/pgbackrest"
    assert command[-1] == "backup"
    assert "--stanza=pg-re8ch" in command and "--type=%i" in command
    assert not any(word.startswith(("/pg/", "/data/")) for word in command)
    assert value("re8ch-postgres-backup@.service", "User") == "postgres"
    assert value("re8ch-postgres-backup@.service", "Restart") == "on-failure"


def test_one_backup_type_is_due_every_day():
    full, diff = (f"re8ch-postgres-backup-{kind}.timer" for kind in ("full", "diff"))
    assert value(full, "Unit") == "re8ch-postgres-backup@full.service"
    assert value(diff, "Unit") == "re8ch-postgres-backup@diff.service"
    covered = [days(value(name, "OnCalendar")) for name in (full, diff)]
    assert covered[0] == {"Sun"}
    assert covered[0] | covered[1] == set(DAYS)
    assert not covered[0] & covered[1]
    assert all(value(name, "Persistent") == "true" for name in (full, diff))


def test_manual_backup_keeps_the_schedule_retention():
    runbook = (COMPONENT / "PG-RE8CH-BACKUP.md").read_text()
    [retention] = re.findall(r"--repo1-retention-full=\d+", value("re8ch-postgres-backup@.service", "ExecStart"))
    first = runbook.split("# First backup", 1)[1].split("# Then the schedule", 1)[0]
    assert retention in first and "--no-expire-auto" in first
