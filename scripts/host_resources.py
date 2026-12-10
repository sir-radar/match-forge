"""Host memory readings and a global, memory-aware slot gate for heavy local jobs.

`gate -- COMMAND` runs COMMAND once a host-wide slot is free and memory is not
under pressure. Slots are `flock` files shared by every checkout of this user,
so builds, tests, restores and benchmarks in separate worktrees queue instead of
swapping each other out. The gate never asks anyone anything: after
`MATCHFORGE_HEAVY_MAX_WAIT` seconds (default 1800) it runs the command anyway
and says so. Nested gated commands (make calling make) pass straight through.

The operating checkout and release copies (standalone clones, never linked
worktrees) do not wait: a release must not queue behind development work. They
still hold a slot while one is free, so worktree jobs wait for them.

`status` prints the memory lines `make services-status` shows. Standard library
only, so the gate adds no environment of its own.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import IO

HELD_ENV = "MATCHFORGE_HEAVY_SLOT"
# Processes of a release backup or restore rehearsal; one running reserves a slot.
RELEASE_DATA_PROCESSES = ("pg_dump", "pg_restore", "restic")
PRESSURE_NAMES = {1: "normal", 2: "warn", 4: "critical"}

Runner = Callable[[list[str]], str]


def run_text(args: list[str]) -> str:
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=10, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


@dataclass(frozen=True)
class Memory:
    total_bytes: int | None
    pressure_level: int | None  # 1 normal, 2 warn, 4 critical (macOS kernel levels)
    free_percent: int | None
    swap_total_mb: float | None
    swap_used_mb: float | None
    swapins: int | None
    swapouts: int | None

    @property
    def pressure(self) -> str:
        if self.pressure_level is None:
            return "unknown"
        return PRESSURE_NAMES.get(self.pressure_level, str(self.pressure_level))


def _int(text: str) -> int | None:
    try:
        return int(text.strip())
    except ValueError:
        return None


def read_memory(run: Runner = run_text) -> Memory:
    """One reading. macOS sysctl and vm_stat; unknown fields stay None elsewhere."""
    swap_total = swap_used = None
    match = re.search(r"total = ([\d.]+)M\s+used = ([\d.]+)M", run(["sysctl", "vm.swapusage"]))
    if match:
        swap_total, swap_used = float(match.group(1)), float(match.group(2))
    vm = run(["vm_stat"])
    ins = re.search(r"Swapins:\s+(\d+)", vm)
    outs = re.search(r"Swapouts:\s+(\d+)", vm)
    return Memory(
        total_bytes=_int(run(["sysctl", "-n", "hw.memsize"])),
        pressure_level=_int(run(["sysctl", "-n", "kern.memorystatus_vm_pressure_level"])),
        free_percent=_int(run(["sysctl", "-n", "kern.memorystatus_level"])),
        swap_total_mb=swap_total,
        swap_used_mb=swap_used,
        swapins=int(ins.group(1)) if ins else None,
        swapouts=int(outs.group(1)) if outs else None,
    )


@dataclass(frozen=True)
class Swapping:
    pages_in: int | None
    pages_out: int | None
    seconds: float

    @property
    def evicting(self) -> bool:
        """Pages written to swap now: new pressure. Swap-ins alone only read back
        pages evicted earlier, which a host with full swap does all day."""
        return (self.pages_out or 0) > 64 * self.seconds

    @property
    def active(self) -> bool:
        # A trickle is normal; sustained paging is what stalls builds.
        return (self.pages_out or 0) + (self.pages_in or 0) > 64 * self.seconds


def swap_activity(first: Memory, second: Memory, seconds: float) -> Swapping:
    def delta(a: int | None, b: int | None) -> int | None:
        return None if a is None or b is None else max(0, b - a)

    return Swapping(
        delta(first.swapins, second.swapins), delta(first.swapouts, second.swapouts), seconds
    )


def sample(
    run: Runner = run_text, seconds: float = 2.0, sleep: Callable[[float], None] = time.sleep
) -> tuple[Memory, Swapping]:
    first = read_memory(run)
    sleep(seconds)
    second = read_memory(run)
    return second, swap_activity(first, second, seconds)


def under_pressure(memory: Memory, swapping: Swapping) -> str | None:
    """Why a new heavy job must wait, or None."""
    if memory.pressure_level is not None and memory.pressure_level >= 4:
        return "memory pressure is critical"
    if memory.pressure_level == 2 and swapping.evicting:
        return "memory pressure is elevated and the host is swapping out"
    return None


def default_slots(memory: Memory) -> int:
    """One heavy job per 8 GiB of RAM, between one and four: two on a 16 GB Mac."""
    configured = _int(os.environ.get("MATCHFORGE_HEAVY_SLOTS", ""))
    if configured and configured > 0:
        return configured
    if not memory.total_bytes:
        return 2
    return max(1, min(4, memory.total_bytes // (8 * 1024**3)))


def release_data_job_running(run: Runner = run_text) -> bool:
    names = {Path(line.strip()).name for line in run(["ps", "-axo", "comm="]).splitlines()}
    return any(name in names for name in RELEASE_DATA_PROCESSES)


def state_root() -> Path:
    override = os.environ.get("MATCHFORGE_STATE_ROOT")
    return Path(override) if override else Path.home() / ".local" / "state" / "matchforge"


def is_linked_worktree(cwd: Path) -> bool:
    out = run_text(
        [
            "git",
            "-C",
            str(cwd),
            "rev-parse",
            "--path-format=absolute",
            "--git-dir",
            "--git-common-dir",
        ]
    ).split()
    return len(out) == 2 and out[0] != out[1]


@contextlib.contextmanager
def slot(directory: Path, count: int) -> Iterator[IO[str] | None]:
    """Hold the first free slot file, or yield None when all are taken."""
    directory.mkdir(parents=True, exist_ok=True)
    for index in range(count):
        handle = (directory / f"slot-{index}.lock").open("a+")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.close()
            continue
        try:
            handle.seek(0)
            handle.truncate()
            handle.write(f"{os.getpid()} {time.strftime('%Y-%m-%dT%H:%M:%S')} {os.getcwd()}\n")
            handle.flush()
            yield handle
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
            handle.close()
        return
    yield None


def held_slots(directory: Path, count: int) -> list[str]:
    """Owner lines of slots held now (a probe that takes and releases free ones)."""
    held = []
    for index in range(count):
        path = directory / f"slot-{index}.lock"
        if not path.exists():
            continue
        with path.open("a+") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(handle, fcntl.LOCK_UN)
            except BlockingIOError:
                handle.seek(0)
                held.append(handle.read().strip() or "held")
    return held


def fan_out(env: dict[str, str], jobs: int) -> dict[str, str]:
    """Cap compiler and pytest fan-out at ``jobs`` unless the caller chose it."""
    value = str(max(1, jobs))
    env = dict(env)
    env.setdefault("CARGO_BUILD_JOBS", value)
    if "-p=" not in env.get("GOFLAGS", ""):
        env["GOFLAGS"] = f"{env.get('GOFLAGS', '')} -p={value}".strip()
    env.setdefault("UV_CONCURRENT_BUILDS", value)
    if "PYTEST_XDIST_AUTO_NUM_WORKERS" in env:  # make test-coverage's -n auto
        workers = int(env["PYTEST_XDIST_AUTO_NUM_WORKERS"] or value)
        env["PYTEST_XDIST_AUTO_NUM_WORKERS"] = str(max(1, min(workers, int(value))))
    return env


def reduced_parallelism(env: dict[str, str], cpus: int) -> dict[str, str]:
    """Halve compiler fan-out while memory is tight, unless the caller chose it."""
    return fan_out(env, cpus // 4)


def cpu_share(cpus: int, slots: int, *, pressure: bool = False, overdue: bool = False) -> int:
    """A heavy job's equal share of the CPUs, so slot holders do not oversubscribe the
    host; halved under memory pressure or when the job runs without a slot."""
    share = max(1, cpus // max(1, slots))
    return max(1, share // 2) if pressure or overdue else share


QUEUE = "queue"
OVERFLOW = "overflow"
WAIT_LOG = "waits.jsonl"
WAIT_LOG_LIMIT = 1_000_000
LOW_PRIORITY_ENV = "MATCHFORGE_HEAVY_LOW_PRIORITY"
LOW_PRIORITY_MAX_WAIT_ENV = "MATCHFORGE_HEAVY_LOW_PRIORITY_MAX_WAIT"
DEFAULT_LOW_PRIORITY_MAX_WAIT = 600.0


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _ticket_sort_key(
    path: Path, *, now: float, low_priority_max_wait: float
) -> tuple[int, int, str]:
    """Order normal (tier 0) tickets ahead of low-priority (tier 1) unless aged."""
    parts = path.stem.split("-")
    if len(parts) >= 3:
        tier = _int(parts[0]) or 0
        stamp = _int(parts[1]) or 0
    else:
        tier = 0
        stamp = _int(parts[0]) or 0
    if tier > 0:
        with contextlib.suppress(OSError):
            if now - path.stat().st_mtime >= low_priority_max_wait:
                tier = 0
    return (tier, stamp, path.name)


def queue_position(directory: Path, ticket: Path, *, now: float | None = None) -> int:
    """Waiters ahead of ``ticket``; tickets of processes that died are removed."""
    low_priority_max_wait = float(
        os.environ.get(LOW_PRIORITY_MAX_WAIT_ENV, str(DEFAULT_LOW_PRIORITY_MAX_WAIT))
    )
    current_time = time.time() if now is None else now
    ahead = 0
    tickets = sorted(
        (directory / QUEUE).glob("*.ticket"),
        key=lambda path: _ticket_sort_key(
            path, now=current_time, low_priority_max_wait=low_priority_max_wait
        ),
    )
    for path in tickets:
        if path == ticket:
            return ahead
        pid = _int(path.stem.rsplit("-", 1)[-1])
        if pid is None or not _alive(pid):
            path.unlink(missing_ok=True)  # an abandoned wait never blocks the queue
            continue
        ahead += 1
    return ahead


def record_wait(directory: Path, entry: dict[str, object]) -> None:
    """Append one gate outcome; the log keeps at most about two megabytes."""
    path = directory / WAIT_LOG
    with contextlib.suppress(OSError):
        if path.exists() and path.stat().st_size > WAIT_LOG_LIMIT:
            path.replace(path.with_suffix(".jsonl.1"))
        with path.open("a") as handle:
            handle.write(json.dumps(entry, sort_keys=True) + "\n")


def gate(
    command: list[str],
    *,
    label: str,
    run: Runner = run_text,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    execute: Callable[[list[str], dict[str, str]], int] | None = None,
    priority: bool | None = None,
) -> int:
    execute = execute or (lambda cmd, env: subprocess.call(cmd, env=env))
    if os.environ.get(HELD_ENV):
        return execute(command, dict(os.environ))
    if priority is None:
        priority = not is_linked_worktree(Path.cwd())
    max_wait = float(os.environ.get("MATCHFORGE_HEAVY_MAX_WAIT", "1800"))
    started = clock()
    said = None
    directory = state_root() / "heavy-jobs"
    (directory / QUEUE).mkdir(parents=True, exist_ok=True)
    # First come, first served within each tier: ordinary runs (tier 0) precede
    # low-priority regression runs (tier 1) unless a tier 1 ticket has aged past its cap.
    tier = 1 if (not priority and os.environ.get(LOW_PRIORITY_ENV) == "1") else 0
    ticket = directory / QUEUE / f"{tier}-{time.time_ns():020d}-{os.getpid()}.ticket"
    ticket.touch()
    try:
        while True:
            memory, swapping = sample(run, 1.0, sleep)
            count = default_slots(memory)
            if not priority and release_data_job_running(run) and count > 1:
                count -= 1
            reason = None if priority else under_pressure(memory, swapping)
            free = count - len(held_slots(directory, count))
            ahead = 0 if priority else queue_position(directory, ticket)
            turn = priority or ahead < free
            waited = round(clock() - started, 1)
            overdue = not priority and waited >= max_wait
            with contextlib.ExitStack() as stack:
                handle = stack.enter_context(slot(directory, count)) if turn else None
                # After max_wait the head of the queue may borrow the single overflow slot,
                # but never past memory pressure: the wait limit bounds slot starvation
                # (a stuck holder), not the host's hard memory limit.
                spare = handle is None and overdue and reason is None and ahead == 0
                if spare:
                    handle = stack.enter_context(slot(directory / OVERFLOW, 1))
                if priority or (handle is not None and reason is None):
                    if spare:
                        print(
                            f"heavy-job gate: ran {label} in the overflow slot after waiting"
                            f" {max_wait:g}s, with half its CPU share",
                            file=sys.stderr,
                        )
                    outcome = "overflow" if spare else ("slot" if handle else "priority")
                    record_wait(
                        directory,
                        {
                            "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                            "label": label,
                            "waited": waited,
                            "slots": count,
                            "outcome": outcome,
                            "cwd": os.getcwd(),
                        },
                    )
                    ticket.unlink(missing_ok=True)
                    return _run_held(
                        command, label, memory, execute, count, overdue=spare, priority=priority
                    )
            why = reason or (
                f"all {count} heavy-job slots are in use"
                if free <= 0
                else f"{ahead} earlier job(s) waiting"
            )
            if why != said:
                print(f"heavy-job gate: {label} waits: {why}", file=sys.stderr)
                said = why
            sleep(5.0)
    finally:
        ticket.unlink(missing_ok=True)


def _run_held(
    command: list[str],
    label: str,
    memory: Memory,
    execute: Callable[[list[str], dict[str, str]], int],
    slots: int = 1,
    *,
    overdue: bool = False,
    priority: bool = False,
) -> int:
    env = dict(os.environ)
    env[HELD_ENV] = label
    pressure = memory.pressure_level is not None and memory.pressure_level >= 2
    cpus = os.cpu_count() or 4
    if priority:  # releases keep the whole host unless memory is tight
        return execute(command, reduced_parallelism(env, cpus) if pressure else env)
    env = fan_out(env, cpu_share(cpus, slots, pressure=pressure, overdue=overdue))
    return execute(command, env)


def status_lines(run: Runner = run_text) -> list[str]:
    memory, swapping = sample(run, 2.0)
    lines = [
        f"  memory pressure: {memory.pressure}"
        + (f" ({memory.free_percent}% free)" if memory.free_percent is not None else "")
    ]
    if memory.swap_used_mb is not None and memory.swap_total_mb is not None:
        used, total = memory.swap_used_mb / 1024, memory.swap_total_mb / 1024
        lines.append(
            f"  swap: {used:.1f} of {total:.1f} GiB used;"
            f" last 2s {swapping.pages_in or 0} pages in, {swapping.pages_out or 0} out"
            + (" (actively swapping)" if swapping.active else "")
        )
    count = default_slots(memory)
    held = held_slots(state_root() / "heavy-jobs", count)
    lines.append(
        f"  heavy-job slots: {len(held)} of {count} in use"
        + ("".join(f"\n    {owner}" for owner in held))
    )
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Host memory readings and the heavy-job gate.")
    sub = parser.add_subparsers(dest="action", required=True)
    gated = sub.add_parser("gate", help="run a heavy command under the host-wide slot gate")
    gated.add_argument("--label", default="job")
    gated.add_argument("command", nargs=argparse.REMAINDER)
    sub.add_parser("status")
    args = parser.parse_args(argv)
    if args.action == "status":
        print("\n".join(status_lines()))
        return 0
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("gate needs a command after --")
    return gate(command, label=args.label)


if __name__ == "__main__":
    raise SystemExit(main())
