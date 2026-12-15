"""Weeks of daily backups, expiration, archive failure and restores on a disposable cluster.

Needs an image with pgBackRest and libfaketime (the CI rehearsal job builds it) named by
MATCHFORGE_PITR_IMAGE. PostgreSQL and pgBackRest run on a simulated clock, so time-based
retention expires real backups. The container has no network and no host mounts.
"""

import os
import re
import subprocess
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from scripts.pitr_storage import (
    Cluster,
    backups,
    evaluate,
    expire,
    load_policy,
    missing_segments,
    observe,
    oldest_recoverable,
    segment_number,
)

IMAGE = os.environ.get("MATCHFORGE_PITR_IMAGE")
pytestmark = pytest.mark.skipif(not IMAGE, reason="MATCHFORGE_PITR_IMAGE names no image")
ROOT = Path(__file__).resolve().parents[1]
START = datetime(2026, 1, 1, 12, tzinfo=UTC)
DAYS = 18
ENV = (
    "LD_PRELOAD=$(ls /usr/lib/*/faketime/libfaketime.so.1) FAKETIME_TIMESTAMP_FILE=/tmp/clock"
    " FAKETIME_NO_CACHE=1 FAKETIME_DONT_FAKE_MONOTONIC=1 TZ=UTC"
)


class Rehearsal:
    def __init__(self, name: str) -> None:
        self.name, self.now = name, START
        # Commands reach the container through a shell that sets the simulated clock.
        prefix = ["docker", "exec", "-u", "postgres", name, "sh", "-c", f'{ENV} "$@"', "sh"]
        self.cluster = Cluster(
            prefix, "/tmp/backrest.conf", "operating", ["psql", "-h", "/tmp", "-d", "postgres"]
        )

    def shell(self, script: str) -> str:
        return self.cluster.run("sh", "-euc", script)

    def sql(self, statement: str) -> str:
        return self.cluster.run(*self.cluster.psql, "-XAtqc", statement).strip()

    def at(self, moment: datetime) -> None:
        """Move the clock. It advances in real time from ``moment``."""
        offset = int(moment.timestamp() - time.time())
        subprocess.run(
            [
                "docker",
                "exec",
                "-u",
                "postgres",
                self.name,
                "sh",
                "-c",
                f"echo {offset:+d} > /tmp/clock.new && mv /tmp/clock.new /tmp/clock",
            ],
            check=True,
        )
        self.now = moment

    def clock(self) -> datetime:
        return datetime.fromtimestamp(int(self.cluster.run("date", "+%s")), UTC)

    def archive(self) -> None:
        self.sql("SELECT pg_switch_wal()")
        self.cluster.manager("check")

    def restore(self, target: datetime) -> list[int]:
        """Rows of a separate cluster restored to ``target``."""
        self.shell(
            "rm -rf /tmp/restored; mkdir -m 700 /tmp/restored;"
            " pgbackrest --config=/tmp/backrest.conf --stanza=operating"
            f" --pg1-path=/tmp/restored --type=time --target='{target:%Y-%m-%d %H:%M:%S+00}'"
            " --target-action=promote restore;"
            " pg_ctl -D /tmp/restored -l /tmp/restored.log -t 120 -w start"
            " -o '-p 5433 -c archive_mode=off' >/dev/null"
        )
        try:
            query = "psql -h /tmp -p 5433 -d postgres -XAtqc"
            self.shell(f'until [ "$({query} "SELECT pg_is_in_recovery()")" = f ]; do sleep 1; done')
            found = self.shell(f'{query} "SELECT day FROM probe ORDER BY day"')
        finally:
            self.shell("pg_ctl -D /tmp/restored -m immediate -w stop >/dev/null")
        return [int(line) for line in found.split()]


def operating_policy_config() -> str:
    """The proposed configuration itself, with only disposable paths and speed changed."""
    text = (ROOT / "infrastructure/pitr/pgbackrest.conf.example").read_text()
    text = re.sub(
        r"^(repo1-path|spool-path|pg1-path|pg1-user|repo1-cipher-type|log-level-.*)=.*$",
        "",
        text,
        flags=re.MULTILINE,
    )
    general = (
        "[global]\nrepo1-path=/tmp/repository\nspool-path=/tmp/spool\nlock-path=/tmp/lock\n"
        "log-level-file=off\nlog-level-console=error\nstart-fast=y\n"
        "repo1-cipher-type=aes-256-cbc\nrepo1-cipher-pass=disposable-rehearsal\n"
    )
    return text.replace("[global]\n", general) + "pg1-path=/tmp/data\npg1-socket-path=/tmp\n"


@pytest.fixture
def rehearsal() -> Iterator[Rehearsal]:
    name = f"matchforge-pitr-{uuid4().hex[:8]}"
    subprocess.run(
        [
            "docker",
            "run",
            "-d",
            "--rm",
            "--name",
            name,
            "--network",
            "none",
            "--memory",
            "768m",
            "--tmpfs",
            "/tmp:rw,size=2g,mode=1777",
            "--user",
            "postgres",
            "--entrypoint",
            "sleep",
            str(IMAGE),
            "1800",
        ],
        check=True,
        capture_output=True,
    )
    try:
        found = Rehearsal(name)
        found.at(START)
        subprocess.run(
            [
                "docker",
                "exec",
                "-i",
                "-u",
                "postgres",
                name,
                "sh",
                "-c",
                "cat > /tmp/backrest.conf; mkdir /tmp/repository /tmp/spool /tmp/lock",
            ],
            input=operating_policy_config().encode(),
            check=True,
        )
        found.shell(
            "initdb --no-sync --auth=trust -U postgres -D /tmp/data >/dev/null;"
            ' printf "%s\\n" "listen_addresses=\'\'" "unix_socket_directories=\'/tmp\'"'
            " 'archive_mode=on' 'max_wal_size=64MB' 'min_wal_size=32MB'"
            " \"archive_command='pgbackrest --config=/tmp/backrest.conf --stanza=operating"
            " archive-push %p'\" >> /tmp/data/postgresql.conf;"
            " pg_ctl -D /tmp/data -l /tmp/data.log -w start >/dev/null"
        )
        found.cluster.manager("stanza-create")
        yield found
    finally:
        subprocess.run(["docker", "rm", "-f", name], check=False, capture_output=True)


def test_seven_day_window_survives_weeks_of_expiration_and_an_outage(
    rehearsal: Rehearsal, tmp_path: Path
) -> None:
    policy, cluster = load_policy(), rehearsal.cluster
    hold = tmp_path / "hold.json"
    rehearsal.sql("CREATE TABLE probe(day int, filler text)")
    marks: dict[int, datetime] = {}
    fulls, held, peak = [], [], 0
    for day in range(DAYS):
        rehearsal.at(START + timedelta(days=day))
        cluster.manager("--type=full", "backup")
        peak = max(peak, len(backups(cluster.info())))
        assert expire(cluster, policy, hold, rehearsal.clock) == []
        rehearsal.sql(
            f"INSERT INTO probe VALUES ({day}, (SELECT string_agg(md5(g::text), '')"
            " FROM generate_series(1, 60000) g))"
        )
        # The target lies between this day's row and the next day's.
        marks[day] = rehearsal.now + timedelta(hours=1)
        rehearsal.at(marks[day] + timedelta(hours=1))
        rehearsal.archive()
        info, segments = cluster.info(), cluster.segments()
        reach = oldest_recoverable(info, segments)
        assert reach is not None
        assert reach <= max(START + timedelta(minutes=10), rehearsal.clock() - timedelta(days=7))
        fulls.append(len(backups(info)))
        held.append(len(segments))
    # Both stop growing once the window is full: expiration reclaims backups and WAL. The
    # storage ceiling in docs/recovery.md counts these ten fulls.
    print(f"fulls per day {fulls}, peak {peak}; archived segments per day {held}")
    assert max(fulls) <= 9 and peak <= 10
    assert max(held[-5:]) <= max(held[8:13]) + 2

    newest = DAYS - 1
    assert rehearsal.restore(marks[newest - 7]) == list(range(newest - 6))
    assert rehearsal.restore(marks[newest - 3]) == list(range(newest - 2))
    with pytest.raises(RuntimeError):
        rehearsal.restore(marks[0])  # Older than the window: expired, and refused.

    # The archive becomes unwritable. Nothing is dropped, and the guard says so.
    first = observe(cluster, "/tmp", "/tmp/repository", {"window_reached": True})
    assert evaluate(first, policy, rehearsal.now).level in ("OK", "NOTICE")
    rehearsal.shell("find /tmp/repository/archive -type d -exec chmod 500 {} +")
    for _ in range(4):
        rehearsal.sql("INSERT INTO probe VALUES (100, ''); ")
        rehearsal.sql("SELECT pg_switch_wal()")
    deadline = time.monotonic() + 120
    while int(rehearsal.sql("SELECT failed_count FROM pg_stat_archiver")) == 0:
        assert time.monotonic() < deadline
        time.sleep(1)
    rehearsal.at(rehearsal.now + timedelta(minutes=10))
    failing = observe(cluster, "/tmp", "/tmp/repository", first)
    assert failing["ready_segments"] >= 4
    codes = {alert.code for alert in evaluate(failing, policy, rehearsal.now).alerts}
    assert {"ARCHIVE_FAILING", "RPO_AT_RISK"} <= codes
    rehearsal.shell("find /tmp/repository/archive -type d -exec chmod 700 {} +")
    deadline = time.monotonic() + 180
    while int(
        rehearsal.sql("SELECT count(*) FROM pg_ls_archive_statusdir() WHERE name LIKE '%.ready'")
    ):
        assert time.monotonic() < deadline
        time.sleep(1)
    start = segment_number(backups(cluster.info())[0]["archive_start"])
    assert missing_segments(cluster.segments(), start) == 0  # The backlog closed the gap.

    # A lost segment: pgBackRest's verify accepts it, the guard does not, and expiration stops.
    lost = max(cluster.segments()) - 1
    name = f"{lost // 256:08X}{lost % 256:08X}"
    rehearsal.shell(f"rm $(find /tmp/repository/archive -name '*{name}-*')")
    assert "status: ok" in cluster.manager("--output=text", "--verbose", "verify")
    assert "gap" in expire(cluster, policy, hold, rehearsal.clock)[0]
    # A new full backup starts a whole chain again.
    cluster.manager("--type=full", "backup")
    rehearsal.archive()
    assert "gap" not in " ".join(expire(cluster, policy, hold, rehearsal.clock))
