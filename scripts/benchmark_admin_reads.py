"""Measure read-only Admin API latency and response sizes.

Sends only GET requests, sequentially by default, to a local MatchForge API.
Each endpoint is requested once to warm up and then ``--repeat`` times; the
report gives p50/p95/max latency in milliseconds and the response size. With
``--concurrency`` above one, the measured requests for an endpoint run in
parallel to show behaviour under simultaneous Admin page loads.

The API accepts Admin reads from loopback with the trusted web Origin, the same
way the Next server makes them, so no credential is read or stored.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

DEFAULT_PATHS = (
    "/v1/admin/sync-runs",
    "/v1/admin/sync-runs/history?page_size=25",
    "/v1/admin/live-sync/providers?window=24h",
    "/v1/admin/market-readiness/scopes",
    "/v1/admin/work?page_size=20",
    "/v1/admin/resolution/overview",
    "/v1/admin/resolution/identity?page_size=20",
    "/v1/admin/resolution/fixtures?page_size=20",
    "/v1/admin/resolution/results?page_size=20",
    "/v1/admin/external-sources/registry",
    "/v1/admin/external-sources/activity",
    "/v1/admin/rivalry-overview",
    "/v1/admin/rivalries?page_size=20",
    "/v1/admin/rivalry-links",
    "/v1/admin/storage",
    "/v1/admin/backup",
    "/v1/external-predictions?page_size=100",
    "/v1/performance",
)


def measure(base: str, origin: str, path: str, timeout: float) -> tuple[float, int, int]:
    request = urllib.request.Request(
        base + path, headers={"Accept": "application/json", "Origin": origin}
    )
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read()
            status = response.status
    except urllib.error.HTTPError as error:
        body = error.read()
        status = error.code
    return (time.perf_counter() - started) * 1000, status, len(body)


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(fraction * (len(ordered) - 1))))
    return ordered[index]


def run(args: argparse.Namespace) -> dict[str, object]:
    results = []
    for path in args.path or DEFAULT_PATHS:
        measure(args.base, args.origin, path, args.timeout)
        with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
            futures = [
                pool.submit(measure, args.base, args.origin, path, args.timeout)
                for _ in range(args.repeat)
            ]
            samples = [future.result() for future in futures]
        latencies = [sample[0] for sample in samples]
        results.append(
            {
                "path": path,
                "statuses": sorted({sample[1] for sample in samples}),
                "bytes": samples[-1][2],
                "p50_ms": round(statistics.median(latencies), 1),
                "p95_ms": round(percentile(latencies, 0.95), 1),
                "max_ms": round(max(latencies), 1),
            }
        )
        print(json.dumps(results[-1]), file=sys.stderr, flush=True)
    return {
        "measured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "base": args.base,
        "repeat": args.repeat,
        "concurrency": args.concurrency,
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="http://127.0.0.1:8080")
    parser.add_argument("--origin", default="http://127.0.0.1:3000")
    parser.add_argument("--path", action="append", help="endpoint path; repeatable")
    parser.add_argument("--repeat", type=int, default=10)
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--timeout", type=float, default=60)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    if not 1 <= args.repeat <= 200 or not 1 <= args.concurrency <= 32:
        parser.error("--repeat must be 1-200 and --concurrency 1-32")
    report = run(args)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
