"""Apply each reviewed mapping inside a transaction that is always rolled back; report team-mapping effects."""
import json, os, sys, uuid
import psycopg
from pathlib import Path
from football.product.resolution_center import data_root
from football.product.operational_provider_sync import OperationalProviderSync
REPO = Path(__file__).resolve().parents[2]
root = data_root(REPO)
out = []
for x in json.load(open(sys.argv[1])):
    q = x['request']; _, prov, native = q['case_key'].split(':', 2)
    with psycopg.connect(os.environ['DATABASE_URL']) as c:
        c.execute("SET statement_timeout='60s'")
        row = {"case_key": q['case_key']}
        try:
            start = c.execute("SELECT clock_timestamp()").fetchone()[0]
            OperationalProviderSync(c, root, provider_code=prov).apply_reviewed_mapping(
                native, uuid.UUID(q['candidate']['fixture_id']), source_snapshot_id=uuid.UUID(q['candidate']['source_snapshot_id']))
            moved = c.execute("""
              SELECT p.code, m.provider_team_id, old.effective_team_id, m.effective_team_id,
                (SELECT count(*) FROM football.product_fixtures f WHERE old.effective_team_id IN (f.home_team_id,f.away_team_id) AND f.kickoff_at>now()
                   AND EXISTS (SELECT 1 FROM football.match_provider_mappings mm WHERE mm.match_id=f.fixture_id AND mm.valid_to IS NULL AND mm.provider_id=m.provider_id))
              FROM football.product_effective_team_mappings m JOIN football.providers p ON p.id=m.provider_id
              LEFT JOIN football.product_effective_team_mappings old ON old.provider_id=m.provider_id AND old.provider_team_id=m.provider_team_id AND old.valid_to=m.valid_from
              WHERE m.valid_from>=%s""", (start,)).fetchall()
            adm = c.execute("SELECT entity_type||':'||disposition||':'||reason, count(*) FROM football.product_identity_admissions WHERE decided_at>=%s GROUP BY 1", (start,)).fetchall()
            row.update(admissions=dict(adm))
            row.update(status="OK", team_moves=[dict(provider=a, team=b, old=str(o), new=str(n), upcoming_same_provider_on_old=u) for a, b, o, n, u in moved])
        except Exception as e:
            row.update(status="ERROR", error=str(e)[:300])
        finally:
            c.rollback()
        out.append(row); print(json.dumps(row), flush=True)
json.dump(out, open(sys.argv[2], 'w'), indent=1)
