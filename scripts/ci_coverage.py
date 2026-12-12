"""Combined unit and integration coverage evidence for local CI (owner option 1, #903).

Every Python test job (unit and real-PostgreSQL integration shards) runs under a
host-written pytest plugin that records statement and branch arcs of
``python/football/src/football`` per test file (coverage contexts). After the job the
host turns the data into a content-addressed artifact that names the Git blob of every
measured source and test file and the dependency and schema inputs it ran with; the
signed job record lists the artifact digests, so a reused job carries its coverage.

The ``coverage`` verdict combines artifacts, deduplicating overlap:

* each test file's arcs come from the newest artifact that ran that exact test blob,
  so reruns supersede earlier results and deleted or changed tests drop out;
* arcs count only for source files whose blob is unchanged in the merge tree, so
  edited or deleted code is never credited with stale execution;
* an artifact with another coverage version, artifact version, dependency lock or
  (for integration jobs) migration tree is discarded, and a missing or altered
  artifact fails the verdict instead of passing.

Coverage itself computes the totals over every source file in the merge tree (an
unmeasured file counts as uncovered). A full run (baseline or nightly regression)
requires its own complete set and enforces the floor. A pull request projects its
results onto the evidence of the newest verified main commit, then requires the
floor, no regression against the full baseline that evidence descends from, and the
floor on its changed statements. Its verdict is the next pull request's baseline.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
import sqlite3
import tempfile
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

ARTIFACT_VERSION = 1
SOURCE = "python/football/src/football"
DIRECTORY = ".local/ci-coverage"
PLUGIN = "mf_ci_coverage"
# Inputs every artifact depends on; integration artifacts also on the schema.
INPUTS = ("pyproject.toml", "uv.lock")
SCHEMA = "infrastructure/migrations"
COVERAGE_SCHEMA = 7  # coverage.py's SQLite data schema
# Execution before the first test file is collected (conftest imports).
SESSION = "@session"
HUNK = re.compile(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", re.MULTILINE)

PLUGIN_SOURCE = '''"""Written by the local CI host (scripts/ci_coverage.py): measures pytest."""
import os

import coverage
import pytest

os.makedirs(os.path.dirname(os.environ["COVERAGE_FILE"]), exist_ok=True)
_cov = coverage.Coverage(config_file=os.environ["MF_CI_COVERAGE_RC"], data_suffix=True)
_cov.start()
_cov.switch_context("@session")


@pytest.hookimpl(hookwrapper=True)
def pytest_make_collect_report(collector):
    if isinstance(collector, pytest.Module):
        _cov.switch_context(collector.nodeid)  # import-time execution of this test file
    yield


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item, nextitem):
    _cov.switch_context(item.nodeid.split("::", 1)[0])
    yield


def pytest_unconfigure(config):
    _cov.stop()
    _cov.save()
'''


class Incompatible(ValueError):
    """Coverage evidence that cannot be combined: never counted as passing."""


def rc_text(work: Path) -> str:
    """The trusted measurement configuration; the candidate's pyproject never applies."""
    return f"[run]\nbranch = True\nsource =\n    {work / SOURCE}\nparallel = True\n"


def prepare(work: Path) -> None:
    """Write the plugin and configuration into the checkout before any job runs."""
    plugin = work / DIRECTORY / "plugin"
    plugin.mkdir(parents=True, exist_ok=True)
    (plugin / f"{PLUGIN}.py").write_text(PLUGIN_SOURCE)
    (work / DIRECTORY / "coveragerc").write_text(rc_text(work))


def environment(job: str) -> str:
    """The shell prefix that measures every pytest process of ``job``."""
    root = '"$FOOTBALL_PROJECT_ROOT"/' + DIRECTORY
    return (
        f"COVERAGE_FILE={root}/{job}/.coverage MF_CI_COVERAGE_RC={root}/coveragerc "
        f'PYTHONPATH={root}/plugin PYTEST_ADDOPTS="-p {PLUGIN}" '
    )


def blobs(run: Callable[..., str], commit: str) -> dict[str, str]:
    """Path -> blob of every file in a commit, plus the schema directory's tree."""
    found = {}
    for line in run("ls-tree", "-r", commit).splitlines():
        meta, _, path = line.partition("\t")
        found[path] = meta.split()[2]
    schema = [blob for path, blob in found.items() if path.startswith(SCHEMA + "/")]
    found[SCHEMA + "/"] = hashlib.sha256(" ".join(sorted(schema)).encode()).hexdigest()
    return found


def inputs(job: str, tree: dict[str, str]) -> dict[str, str]:
    paths = [*INPUTS, *([SCHEMA + "/"] if job.startswith("integration") else [])]
    return {path: tree.get(path, "") for path in paths}


def read_data(path: Path, work: Path) -> tuple[str, dict[str, dict[str, set[tuple[int, int]]]]]:
    """Coverage version and context -> source file -> arcs from one data file."""
    prefixes = {f"{work}/", f"{work.resolve()}/"}
    found: dict[str, dict[str, set[tuple[int, int]]]] = {}
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as db:
        (schema,) = db.execute("select version from coverage_schema").fetchone()
        meta = dict(db.execute("select key, value from meta"))
        if schema != COVERAGE_SCHEMA or meta.get("has_arcs") not in ("1", "True", "true"):
            raise Incompatible(f"{path.name}: coverage data schema {schema} without arcs")
        rows = db.execute(
            "select file.path, context.context, arc.fromno, arc.tono from arc "
            "join file on file.id = arc.file_id join context on context.id = arc.context_id"
        )
        for absolute, context, start, end in rows:
            prefix = next((p for p in prefixes if absolute.startswith(p)), None)
            relative = absolute[len(prefix) :] if prefix else ""
            if relative.startswith(SOURCE + "/"):
                found.setdefault(context, {}).setdefault(relative, set()).add((start, end))
    return str(meta.get("version", "")), found


def collect(work: Path, job: str, tree: dict[str, str], created: str, store: Path) -> str | None:
    """Store this job's coverage as an artifact and return its digest (None: nothing ran)."""
    files = sorted((work / DIRECTORY / job).glob(".coverage.*"))
    if not files:
        return None
    versions = set()
    contexts: dict[str, dict[str, set[tuple[int, int]]]] = {}
    for path in files:
        version, found = read_data(path, work)
        versions.add(version)
        for context, measured in found.items():
            for source, arcs in measured.items():
                contexts.setdefault(context, {}).setdefault(source, set()).update(arcs)
    if len(versions) != 1:
        raise Incompatible(f"{job}: mixed coverage versions {sorted(versions)}")
    sources = sorted({source for measured in contexts.values() for source in measured})
    artifact = {
        "version": ARTIFACT_VERSION,
        "coverage": versions.pop(),
        "job": job,
        "created_at": created,
        "inputs": inputs(job, tree),
        "sources": {source: tree.get(source, "") for source in sources},
        "tests": {
            context: tree.get(context, "") for context in contexts if context not in ("", SESSION)
        },
        "arcs": {
            context: {source: sorted(arcs) for source, arcs in sorted(measured.items())}
            for context, measured in sorted(contexts.items())
        },
    }
    return save(store, artifact)


def save(store: Path, artifact: dict[str, Any]) -> str:
    payload = gzip.compress(json.dumps(artifact, sort_keys=True).encode(), mtime=0)
    digest = hashlib.sha256(payload).hexdigest()
    store.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = store / f"{digest}.json.gz"
    if not path.exists():
        staging = path.with_suffix(".tmp")
        staging.write_bytes(payload)
        staging.chmod(0o600)
        staging.replace(path)
    return digest


def load(store: Path, digest: str) -> dict[str, Any]:
    """An artifact whose bytes still match the digest the signed record names."""
    path = store / f"{digest}.json.gz"
    try:
        payload = path.read_bytes()
    except OSError as error:
        raise Incompatible(f"coverage artifact {digest[:12]} is missing") from error
    if hashlib.sha256(payload).hexdigest() != digest:
        raise Incompatible(f"coverage artifact {digest[:12]} was altered")
    return {**json.loads(gzip.decompress(payload)), "digest": digest}


def verified(store: Path, digests: Iterable[str]) -> bool:
    try:
        for digest in digests:
            load(store, digest)
    except (Incompatible, ValueError, OSError):
        return False
    return True


def compatible(
    artifacts: list[dict[str, Any]], tree: dict[str, str], version: str
) -> tuple[list[dict[str, Any]], list[str]]:
    """Artifacts measured like this tree would be, and why any other was set aside."""
    notes = []
    usable = []
    for artifact in artifacts:
        job = artifact.get("job", "?")
        if artifact.get("version") != ARTIFACT_VERSION or artifact.get("coverage") != version:
            notes.append(f"{job}: coverage {artifact.get('coverage')} is not {version}")
        elif artifact.get("inputs") != inputs(job, tree):
            notes.append(f"{job}: dependencies or schema changed since {artifact['created_at']}")
        else:
            usable.append(artifact)
    return usable, notes


def combine(
    artifacts: list[dict[str, Any]], tree: dict[str, str], version: str
) -> tuple[dict[str, set[tuple[int, int]]], list[str], list[str]]:
    """Arcs per current source file from compatible, current evidence (oldest first),
    the digests of the artifacts that still contribute, and why any was set aside."""
    usable, notes = compatible(artifacts, tree, version)
    chosen: dict[tuple[str, str], dict[str, Any]] = {}
    ordered = sorted(enumerate(usable), key=lambda item: (item[1]["created_at"], item[0]))
    for _order, artifact in ordered:
        for context in artifact["arcs"]:
            if context and artifact["tests"].get(context) == tree.get(context, "-"):
                chosen[(artifact["job"], context)] = artifact  # the newest run wins
    picked = [(context, artifact) for (_job, context), artifact in chosen.items()]
    live = {id(artifact) for artifact in chosen.values()}
    # Session start-up (conftest imports) of a run that still contributes a test file.
    picked += [
        (context, artifact)
        for artifact in usable
        if id(artifact) in live
        for context in ("", SESSION)
        if context in artifact["arcs"]
    ]
    arcs: dict[str, set[tuple[int, int]]] = {}
    for context, artifact in picked:
        for source, found in artifact["arcs"][context].items():
            if artifact["sources"].get(source) == tree.get(source, "-"):
                arcs.setdefault(source, set()).update(map(tuple, found))
    return arcs, [a["digest"] for a in usable if id(a) in live], notes


def report(
    work: Path, arcs: dict[str, set[tuple[int, int]]], tree: dict[str, str]
) -> dict[str, Any]:
    """coverage.py's own JSON report of the combined arcs over every current source file."""
    import coverage
    from coverage.data import CoverageData

    with tempfile.TemporaryDirectory(dir=work / DIRECTORY) as scratch:
        data = CoverageData(basename=str(Path(scratch) / ".coverage"))
        data.add_arcs({str(work / source): found for source, found in arcs.items()})
        every = [p for p in tree if p.startswith(SOURCE + "/") and p.endswith(".py")]
        data.touch_files([str(work / path) for path in every])
        data.write()
        rc = Path(scratch) / "coveragerc"
        rc.write_text(rc_text(work))
        cov = coverage.Coverage(data_file=data.base_filename(), config_file=str(rc))
        cov.load()
        output = Path(scratch) / "report.json"
        cov.json_report(outfile=str(output), ignore_errors=False)
        found = json.loads(output.read_text())
    root = work.resolve()
    files = {}
    for name, measured in found["files"].items():
        # coverage.py names files relative to this process's directory when inside it.
        absolute = Path(name if Path(name).is_absolute() else Path.cwd() / name).resolve()
        files[str(absolute.relative_to(root))] = measured
    return {"totals": found["totals"], "files": files}


def changed_lines(run: Callable[..., str], base: str, commit: str) -> dict[str, set[int]]:
    """Added or changed line numbers of each football source file in ``commit``."""
    lines: dict[str, set[int]] = {}
    names = run("diff", "--name-only", "--diff-filter=AM", base, commit, "--", SOURCE)
    for path in names.split():
        if path.endswith(".py"):
            diff = run("diff", "-U0", base, commit, "--", path)
            for start, count in HUNK.findall(diff):
                first = int(start)
                lines.setdefault(path, set()).update(
                    range(first, first + (int(count) if count else 1))
                )
    return lines


def changed_shortfall(
    found: dict[str, Any], changed: dict[str, set[int]], floor: float
) -> str | None:
    """Why the changed statements miss the floor, or None when they meet it."""
    covered = total = 0
    worst = []
    for path, lines in sorted(changed.items()):
        measured = found["files"].get(path)
        if measured is None:  # not a measurable Python file
            continue
        executed = set(measured["executed_lines"]) & lines
        statements = (set(measured["executed_lines"]) | set(measured["missing_lines"])) & lines
        covered, total = covered + len(executed), total + len(statements)
        if missing := len(statements) - len(executed):
            worst.append((missing, path))
    if not total or 100 * covered / total >= floor:
        return None
    names = ", ".join(f"{path} ({missing} uncovered)" for missing, path in sorted(worst)[::-1][:3])
    return f"{100 * covered / total:.1f}% of {total} changed statements (floor {floor:g}%): {names}"


def floor(pyproject: str) -> float:
    import tomllib

    return float(tomllib.loads(pyproject)["tool"]["coverage"]["report"]["fail_under"])


def total(found: dict[str, Any]) -> float:
    return float(found["totals"]["percent_covered"])


def stale(store: Path, referenced: set[str], days: int = 14) -> list[str]:
    """Artifacts no signed record names any more, after ``days``."""
    removed = []
    for path in store.glob("*.json.gz"):
        digest = path.name.removesuffix(".json.gz")
        if digest not in referenced and path.stat().st_mtime < time.time() - days * 86400:
            path.unlink(missing_ok=True)
            removed.append(digest)
    return removed


def host_version() -> str:
    """The host's coverage version: verdicts analyze with the version that measured."""
    import coverage

    return str(coverage.__version__)
