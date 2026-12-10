from __future__ import annotations

import contextlib
import json
import os
from collections.abc import Sequence
from pathlib import Path

import pytest

from scripts import host_resources as hr

VM_STAT = "Mach Virtual Memory Statistics:\nSwapins:  {ins}.\nSwapouts:  {outs}.\n"


def fake_host(level: int, swaps: list[tuple[int, int]], memsize: int = 16 * 1024**3, ps: str = ""):
    readings = iter(swaps)

    def run(args: Sequence[str]) -> str:
        joined = " ".join(args)
        if joined == "vm_stat":
            ins, outs = next(readings)
            return VM_STAT.format(ins=ins, outs=outs)
        if "vm.swapusage" in joined:
            return "vm.swapusage: total = 4096.00M  used = 1024.50M  free = 3071.50M  (encrypted)"
        if "hw.memsize" in joined:
            return f"{memsize}\n"
        if "pressure_level" in joined:
            return f"{level}\n"
        if "memorystatus_level" in joined:
            return "40\n"
        if args[0] == "ps":
            return ps
        return ""

    return run


def test_reads_macos_memory_and_swap() -> None:
    memory = hr.read_memory(fake_host(2, [(10, 20)]))
    assert (memory.pressure, memory.free_percent) == ("warn", 40)
    assert (memory.swap_total_mb, memory.swap_used_mb) == (4096.0, 1024.5)
    assert (memory.swapins, memory.swapouts) == (10, 20)


@pytest.mark.parametrize(
    ("level", "swaps", "waits"),
    [
        (1, [(0, 0), (9_000, 9_000)], False),  # normal pressure never waits
        (2, [(0, 0), (1, 1)], False),  # elevated but not paging
        (2, [(0, 0), (500, 500)], True),  # elevated and paging
        (2, [(0, 0), (50_000, 0)], False),  # reading back old swap only
        (4, [(0, 0), (0, 0)], True),  # critical
    ],
)
def test_waits_only_under_real_pressure(level: int, swaps, waits: bool) -> None:
    memory, swapping = hr.sample(fake_host(level, swaps), 1.0, lambda _: None)
    assert (hr.under_pressure(memory, swapping) is not None) is waits


def test_two_slots_on_a_16_gb_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MATCHFORGE_HEAVY_SLOTS", raising=False)
    assert hr.default_slots(hr.read_memory(fake_host(1, [(0, 0)]))) == 2
    assert hr.default_slots(hr.read_memory(fake_host(1, [(0, 0)], memsize=64 * 1024**3))) == 4
    monkeypatch.setenv("MATCHFORGE_HEAVY_SLOTS", "1")
    assert hr.default_slots(hr.read_memory(fake_host(1, [(0, 0)]))) == 1


def test_slots_are_exclusive(tmp_path: Path) -> None:
    with hr.slot(tmp_path, 2) as first, hr.slot(tmp_path, 2) as second:
        assert first is not None and second is not None
        with hr.slot(tmp_path, 2) as third:
            assert third is None
        assert len(hr.held_slots(tmp_path, 2)) == 2
    assert hr.held_slots(tmp_path, 2) == []


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def gate_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("MATCHFORGE_STATE_ROOT", str(tmp_path))
    monkeypatch.delenv(hr.HELD_ENV, raising=False)
    # make test-coverage sets it for its own workers; gate tests choose it themselves.
    # A caller's fan-out (an outer make or gate) must not leak into these tests.
    for name in (
        "PYTEST_XDIST_AUTO_NUM_WORKERS",
        "GOFLAGS",
        "CARGO_BUILD_JOBS",
        "UV_CONCURRENT_BUILDS",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MATCHFORGE_HEAVY_SLOTS", "1")
    return tmp_path / "heavy-jobs"


def test_gate_runs_with_a_held_slot_and_marks_nesting(gate_env: Path) -> None:
    seen: list[dict[str, str]] = []
    clock = Clock()

    def execute(command: list[str], env: dict[str, str]) -> int:
        seen.append(env)
        assert len(hr.held_slots(gate_env, 1)) == 1
        return 7

    code = hr.gate(
        ["true"],
        label="build-rust",
        run=fake_host(1, [(0, 0)] * 2),
        sleep=clock.sleep,
        clock=clock,
        execute=execute,
        priority=False,
    )
    assert code == 7 and seen[0][hr.HELD_ENV] == "build-rust"
    assert hr.held_slots(gate_env, 1) == []


def test_nested_gate_passes_straight_through(gate_env: Path, monkeypatch) -> None:
    monkeypatch.setenv(hr.HELD_ENV, "outer")
    with hr.slot(gate_env, 1):
        assert hr.gate(["true"], label="inner", execute=lambda c, e: 0, priority=False) == 0


def test_worktree_job_waits_for_a_slot_then_runs_without_approval(
    gate_env: Path, monkeypatch
) -> None:
    monkeypatch.setenv("MATCHFORGE_HEAVY_MAX_WAIT", "30")
    clock = Clock()
    with hr.slot(gate_env, 1):
        code = hr.gate(
            ["true"],
            label="test-go",
            run=fake_host(1, [(0, 0)] * 100),
            sleep=clock.sleep,
            clock=clock,
            execute=lambda c, e: 0,
            priority=False,
        )
    assert code == 0 and clock.now >= 30
    waits = (gate_env / "waits.jsonl").read_text().splitlines()
    assert json.loads(waits[-1])["outcome"] == "overflow"


@pytest.mark.parametrize(("level", "overflow_held"), [(4, False), (1, True)])
def test_an_overdue_job_never_passes_memory_pressure_or_a_held_overflow_slot(
    gate_env: Path, monkeypatch, level: int, overflow_held: bool
) -> None:
    monkeypatch.setenv("MATCHFORGE_HEAVY_MAX_WAIT", "10")
    clock = Clock()
    with hr.slot(gate_env, 2), contextlib.ExitStack() as stack:
        if overflow_held:
            stack.enter_context(hr.slot(gate_env / hr.OVERFLOW, 1))
        with pytest.raises(StopIteration):  # the fake host runs out of readings first
            hr.gate(
                ["true"],
                label="test-go",
                run=fake_host(level, [(0, 0)] * 40),
                sleep=clock.sleep,
                clock=clock,
                execute=lambda c, e: pytest.fail("ran past the gate"),
                priority=False,
            )
    assert clock.now > 10


def test_release_copies_never_wait(gate_env: Path) -> None:
    clock = Clock()
    with hr.slot(gate_env, 1):
        hr.gate(
            ["true"],
            label="build",
            run=fake_host(4, [(0, 0), (900, 900)] * 5),
            sleep=clock.sleep,
            clock=clock,
            execute=lambda c, e: 0,
            priority=True,
        )
    assert clock.now < 5


def test_elevated_pressure_reduces_compiler_fan_out(gate_env: Path) -> None:
    envs: list[dict[str, str]] = []
    clock = Clock()
    hr.gate(
        ["true"],
        label="build-go",
        run=fake_host(2, [(0, 0)] * 2),
        sleep=clock.sleep,
        clock=clock,
        execute=lambda c, e: envs.append(e) or 0,
        priority=False,
    )
    assert envs[0]["CARGO_BUILD_JOBS"] and "-p=" in envs[0]["GOFLAGS"]
    assert "PYTEST_XDIST_AUTO_NUM_WORKERS" not in envs[0]
    workers = hr.reduced_parallelism({"PYTEST_XDIST_AUTO_NUM_WORKERS": "6"}, 8)
    assert workers["PYTEST_XDIST_AUTO_NUM_WORKERS"] == "2"  # pytest workers too


def test_a_release_backup_reserves_a_slot(gate_env: Path, monkeypatch) -> None:
    monkeypatch.setenv("MATCHFORGE_HEAVY_SLOTS", "2")
    monkeypatch.setenv("MATCHFORGE_HEAVY_MAX_WAIT", "10")
    clock = Clock()
    with hr.slot(gate_env, 2):  # one development job already running
        hr.gate(
            ["true"],
            label="web-build",
            run=fake_host(1, [(0, 0)] * 100, ps="/usr/bin/pg_restore\n"),
            sleep=clock.sleep,
            clock=clock,
            execute=lambda c, e: 0,
            priority=False,
        )
    assert clock.now >= 10


def test_status_host_section_never_fails_the_command(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import operating_services

    def broken() -> list[str]:
        raise OSError("docker unavailable")

    monkeypatch.setattr(hr, "status_lines", broken)
    assert operating_services.host_lines(Path("/missing.json")) == [
        "  host resources unavailable: docker unavailable"
    ]


def test_older_waiters_go_first_and_abandoned_tickets_never_block(gate_env: Path) -> None:
    queue = gate_env / hr.QUEUE
    queue.mkdir(parents=True)
    dead = queue / "00000000000000000001-999999.ticket"  # a crashed waiter
    dead.touch()
    older = queue / f"00000000000000000002-{os.getppid()}.ticket"  # a live earlier waiter
    older.touch()
    mine = queue / f"00000000000000000003-{os.getpid()}.ticket"
    mine.touch()
    assert hr.queue_position(gate_env, mine) == 1 and not dead.exists()
    older.unlink()
    assert hr.queue_position(gate_env, mine) == 0


def test_each_slot_gets_an_equal_cpu_share_and_waits_are_logged(
    gate_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MATCHFORGE_HEAVY_SLOTS", "2")
    monkeypatch.setenv("PYTEST_XDIST_AUTO_NUM_WORKERS", "6")
    monkeypatch.setattr(hr.os, "cpu_count", lambda: 8)
    envs: list[dict[str, str]] = []
    clock = Clock()
    hr.gate(
        ["true"],
        label="test-coverage",
        run=fake_host(1, [(0, 0)] * 2),
        sleep=clock.sleep,
        clock=clock,
        execute=lambda c, e: envs.append(e) or 0,
        priority=False,
    )
    assert envs[0]["PYTEST_XDIST_AUTO_NUM_WORKERS"] == "4" and "-p=4" in envs[0]["GOFLAGS"]
    assert hr.cpu_share(8, 2, overdue=True) == 2
    logged = json.loads((gate_env / hr.WAIT_LOG).read_text().splitlines()[-1])
    assert logged["label"] == "test-coverage" and logged["outcome"] == "slot"
    assert not list((gate_env / hr.QUEUE).glob("*.ticket"))


def test_ordinary_tickets_precede_low_priority_until_starvation_cap(
    gate_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    queue = gate_env / hr.QUEUE
    queue.mkdir(parents=True)
    monkeypatch.setenv(hr.LOW_PRIORITY_MAX_WAIT_ENV, "600")
    low = queue / f"1-00000000000000000001-{os.getppid()}.ticket"
    low.touch()
    normal = queue / f"0-00000000000000000002-{os.getpid()}.ticket"
    normal.touch()
    # Fresh low-priority ticket stays behind normal ticket.
    assert hr.queue_position(gate_env, normal, now=low.stat().st_mtime + 10) == 0
    assert hr.queue_position(gate_env, low, now=low.stat().st_mtime + 10) == 1
    # Once aged past the cap, the low-priority ticket promotes so it never starves.
    assert hr.queue_position(gate_env, low, now=low.stat().st_mtime + 601) == 0
    assert hr.queue_position(gate_env, normal, now=low.stat().st_mtime + 601) == 1
