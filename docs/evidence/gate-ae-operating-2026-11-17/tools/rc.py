"""Drive the Resolution Center bridge for Gate A/B. Read-only unless --apply.

usage: rc.py preview REQUESTS.json OUT.json
       rc.py apply   PREVIEWED.json OUT.json --keys KEYS.txt
"""

import hashlib
import json
import os
import sys
import uuid
from pathlib import Path

from football.product.resolution_center import data_root, handle

REPO = Path(__file__).resolve().parents[2]
NS = uuid.UUID("6f2d7a0e-5b1c-4c1e-9a77-0e8c1f0a2026")


def actor() -> str:
    token = os.environ["MATCHFORGE_ADMIN_CLI_TOKEN"]
    return "owner:" + hashlib.sha256(token.encode()).hexdigest()[:16]


def preview(src: Path, out: Path) -> None:
    requests = json.loads(src.read_text())
    root = data_root(REPO)
    results = []
    for req in requests:
        clean = {k: v for k, v in req.items() if k != "purpose"}
        resp = handle(REPO, root, {"operation": "preview", "request": clean})
        results.append({"request": req, "response": resp})
        data = resp.get("data") or {}
        print(req["case_key"], resp["status_code"], data.get("allowed"), (resp.get("error") or "")[:120], flush=True)
    out.write_text(json.dumps(results, indent=1, default=str))


def apply(src: Path, out: Path, keys_file: Path) -> None:
    keys = {k.strip() for k in keys_file.read_text().split() if k.strip()}
    previewed = json.loads(src.read_text())
    root = data_root(REPO)
    reqs = []
    for item in previewed:
        req, data = item["request"], item["response"].get("data") or {}
        if req["case_key"] not in keys:
            continue
        if not data.get("allowed"):
            raise SystemExit(f"refusing to apply unqualified {req['case_key']}")
        reqs.append({**req, "evidence_version": data["evidence_version"], "approved": True,
                     "request_id": str(uuid.uuid5(NS, req["case_key"] + ":" + data["evidence_version"]))})
    missing = keys - {r["case_key"] for r in reqs}
    if missing:
        raise SystemExit(f"keys not in preview file: {sorted(missing)[:5]}")
    results = []
    for i in range(0, len(reqs), 20):
        batch = [{k: v for k, v in r.items() if k != "purpose"} for r in reqs[i:i + 20]]
        resp = handle(REPO, root, {"operation": "batch_apply", "requests": batch, "actor": actor()})
        results.append({"requests": batch, "response": resp})
        d = resp.get("data") or {}
        print("batch", i // 20, resp["status_code"], d.get("succeeded"), d.get("blocked"), resp.get("error"), flush=True)
        for it in d.get("items", []):
            if it["status"] != "SUCCEEDED":
                print("  BLOCKED", it["case_key"], it.get("error"), flush=True)
    out.write_text(json.dumps(results, indent=1, default=str))


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "preview":
        preview(Path(sys.argv[2]), Path(sys.argv[3]))
    elif cmd == "apply":
        apply(Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[sys.argv.index("--keys") + 1]))
