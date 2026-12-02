"""Publish post-deployment operation evidence to the GitHub issues it names.

One comment per operation, status and outcome. A hidden marker makes posting
idempotent: a comment already on the issue is found and recorded instead of
posted again, so a crash between posting and saving never duplicates it.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from collections.abc import Callable
from typing import Any

# Statuses worth an issue comment: verified success, and outcomes that need a person.
REPORTABLE = {"COMPLETED", "FAILED", "BLOCKED", "CANCELLED", "SUPERSEDED"}
MARKER = "<!-- matchforge-operation:v1 id={id} report={report} -->"
# Bounded per worker run, so an outage never turns one run into a long loop.
MAX_POSTS = 5

Api = Callable[[str, str, dict[str, Any] | None], Any]


def report_key(progress: dict[str, Any]) -> str | None:
    status = progress.get("status")
    if status not in REPORTABLE:
        return None
    outcome = progress.get("verification") or progress.get("reason") or ""
    digest = hashlib.sha256(f"{status}\n{outcome}".encode()).hexdigest()[:12]
    return f"{status}-{digest}"


def body(operation: dict[str, Any], progress: dict[str, Any], key: str) -> str:
    status = progress["status"]
    lines = [
        MARKER.format(id=operation["id"], report=key),
        f"**Post-deployment operation `{operation['id']}`: {status}**",
        "",
        f"- Purpose: {operation['purpose']}",
        f"- Handler: `{operation['handler']}`, declared by PR #{operation['source_pr']}"
        f" (merge `{operation['merge_sha'][:12]}`)",
    ]
    if sha := progress.get("verified_sha") or progress.get("executing_sha"):
        lines.append(f"- Release: `{sha[:12]}`")
    for label, field in (
        ("Started", "started_at"),
        ("Completed", "completed_at"),
        ("Verification", "verification"),
        ("Reason", "reason"),
    ):
        if progress.get(field):
            lines.append(f"- {label}: {progress[field]}")
    if measurements := progress.get("measurements"):
        # Handlers record either before/after gaps or flat counts.
        gaps = {k: v for k, v in measurements.items() if isinstance(v, dict)}
        counts = {k: v for k, v in measurements.items() if not isinstance(v, dict)}
        if gaps:
            lines += ["", "| Gap | Before | After |", "| --- | ---: | ---: |"]
            for name, values in sorted(gaps.items()):
                lines.append(f"| `{name}` | {values.get('before')} | {values.get('after')} |")
        if counts:
            lines += ["", "| Measure | Value |", "| --- | ---: |"]
            lines += [f"| `{name}` | {value} |" for name, value in sorted(counts.items())]
    if stages := progress.get("stages"):
        lines += ["", "<details><summary>Stage summaries</summary>", "", "```json"]
        lines += [json.dumps(stages, indent=1, sort_keys=True)[:20_000], "```", "</details>"]
    if status != "COMPLETED":
        lines += [
            "",
            "Admin → Releases shows the live checkpoint and retry or disposition options.",
        ]
    lines += ["", "_Posted by the MatchForge release operation worker._"]
    return "\n".join(lines)


def gh_api(method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
    command = ["gh", "api", "--method", method, "-H", "Accept: application/vnd.github+json", path]
    if method == "GET":
        command.insert(2, "--paginate")
        command.insert(3, "--slurp")
    else:
        command += ["--input", "-"]
    result = subprocess.run(
        command,
        input=json.dumps(payload) if payload is not None else None,
        capture_output=True,
        check=True,
        text=True,
        timeout=30,
    )
    return json.loads(result.stdout or "null")


def publish(
    api: Api,
    repository: str,
    operation: dict[str, Any],
    progress: dict[str, Any],
    budget: list[int],
) -> bool:
    """Post this outcome to each linked issue once; True when progress changed."""
    key = report_key(progress)
    issues = operation.get("issues") or []
    if key is None or not issues:
        return False
    reports: dict[str, Any] = progress.setdefault("issue_reports", {})
    changed = False
    for issue in issues:
        entry = reports.get(str(issue)) or {}
        if entry.get("report") == key or budget[0] <= 0:
            continue
        budget[0] -= 1
        marker = MARKER.format(id=operation["id"], report=key)
        base = f"repos/{repository}/issues/{issue}/comments"
        try:
            pages = api("GET", f"{base}?per_page=100", None) or []
            comments = [item for page in pages for item in page]
            existing = next((c for c in comments if marker in (c.get("body") or "")), None)
            comment = existing or api("POST", base, {"body": body(operation, progress, key)})
        except (OSError, ValueError, TypeError, subprocess.SubprocessError) as error:
            progress["issue_report_error"] = f"#{issue}: {type(error).__name__}"
            return True
        reports[str(issue)] = {"report": key, "url": comment.get("html_url")}
        progress.pop("issue_report_error", None)
        changed = True
    return changed
