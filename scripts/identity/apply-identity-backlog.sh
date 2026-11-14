#!/bin/sh
# Owner-run only. Applies the evidence-scored identity backlog plan on the running
# deployment through the Resolution Center API, one request at a time.
#
# Usage: scripts/identity/apply-identity-backlog.sh <OWNER_DECISION_ID> [OUTPUT_DIR]
#
# 1. Rebuilds the plan read-only from live data (`identity-backlog`), so every mapping
#    ID, snapshot and score is the current one. MAPPING_IDS=<file> limits team scoring to
#    the listed mapping UUIDs; PURPOSES="COMPETITION_ADMISSION TEAM_ADMISSION" limits
#    which requests run (default: all, in plan order).
# 2. Previews each request again, so `evidence_version` binds the live evidence, and
#    applies it only when the preview is QUALIFIED. It stops at the first refusal or
#    error; nothing after it is applied. Rerunning rebuilds the plan, so requests already
#    applied drop out and the tier-1 cases they unlock are added.
#
# Needs DATABASE_URL, API_ADDR and MATCHFORGE_ADMIN_CLI_TOKEN in .env. Read the plan
# (OUTPUT_DIR/plan.json and blocked.json) before letting step 2 run: the script waits for
# the owner to type "apply".
set -eu
decision=${1:?usage: apply-identity-backlog.sh <OWNER_DECISION_ID> [OUTPUT_DIR]}
cd "$(dirname "$0")/../.."
out=${2:-.local/identity-backlog/$(date -u +%Y%m%dT%H%M%SZ)}
set -a
. ./.env
set +a
: "${DATABASE_URL:?}" "${API_ADDR:?}" "${MATCHFORGE_ADMIN_CLI_TOKEN:?}"
. ./scripts/toolchain.sh
api="http://$API_ADDR/v1/admin/resolution"

set --
[ -n "${MAPPING_IDS:-}" ] && set -- --mapping-ids "$MAPPING_IDS"
uv run python -m football.product.cli identity-backlog --output-dir "$out" "$@"
printf 'Plan written to %s (plan.json, blocked.json). Type "apply" to continue: ' "$out"
read -r answer
[ "$answer" = apply ] || { echo "Not applied."; exit 0; }

requests="$out/requests.jsonl"
python3 - "$out/plan.json" "$decision" "${PURPOSES:-}" > "$requests" <<'PY'
import json, sys
plan, decision, purposes = json.load(open(sys.argv[1])), sys.argv[2], sys.argv[3].split()
for item in plan:
    if purposes and item["purpose"] not in purposes:
        continue
    body = {key: item[key] for key in ("case_key", "action", "candidate")}
    body["reason"] = f"{decision}: {item['reason']}"[:2000]
    print(json.dumps({"purpose": item["purpose"], "body": body}))
PY

log="$out/apply.jsonl"
: > "$log"
while IFS= read -r line; do
  body=$(printf '%s' "$line" | python3 -c 'import json,sys; print(json.dumps(json.load(sys.stdin)["body"]))')
  preview=$(curl -s -m 120 -X POST -H 'Origin: http://127.0.0.1:3000' \
    -H 'Content-Type: application/json' -d "$body" "$api/preview")
  apply=$(python3 - "$body" "$preview" <<'PY'
import json, sys, uuid
body, preview = json.loads(sys.argv[1]), json.loads(sys.argv[2])
data = preview.get("data", preview)
if not isinstance(data, dict) or data.get("qualification", {}).get("status") != "QUALIFIED":
    sys.exit(f"preview not QUALIFIED: {json.dumps(preview)[:600]}")
body.update(evidence_version=data["evidence_version"], request_id=str(uuid.uuid4()), approved=True)
print(json.dumps(body))
PY
) || { printf '%s\n' "$line" >> "$log"; echo "Stopped: preview refused (see $log)"; exit 1; }
  result=$(curl -s -m 300 -X POST -H "Authorization: Bearer $MATCHFORGE_ADMIN_CLI_TOKEN" \
    -H 'Content-Type: application/json' -d "$apply" "$api/apply")
  python3 -c 'import json,sys; print(json.dumps({"request": json.loads(sys.argv[1]), "result": json.loads(sys.argv[2]) if sys.argv[2].startswith("{") else sys.argv[2][:300]}))' \
    "$line" "$result" | tee -a "$log" | cut -c1-200
  printf '%s' "$result" | python3 -c 'import json,sys; d=json.load(sys.stdin); sys.exit(0 if "error" not in d else 1)' \
    || { echo "Stopped: apply refused (see $log)"; exit 1; }
done < "$requests"
echo "Applied $(wc -l < "$requests" | tr -d ' ') requests. Rerun to pick up the tier-1 cases they unlocked."
