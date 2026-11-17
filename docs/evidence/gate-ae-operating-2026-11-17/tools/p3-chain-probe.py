import os, uuid, json, psycopg
from pathlib import Path
from football.product.resolution_center import data_root
from football.product.operational_provider_sync import OperationalProviderSync
root = data_root(Path('.').resolve())
chain = [("pitchapi","m_00TkE1","98c296ef-4111-5547-b54e-003b16842948","9e901dc8-fd78-5bc2-86dc-76fd1167d1d6"),
         ("pitchapi","m_3xgItg","43b7ef48-7b77-5940-a160-43a14b00808f","9e901dc8-fd78-5bc2-86dc-76fd1167d1d6")]
a = {d['case_key']: d for d in json.load(open('.local/gate-ae-2026-11-17/a-preview-final.json')) for d in [d['request']]}
for k in ('fixture:fotmob:5881205','fixture:fotmob:5881202'):
    chain.append(("fotmob", k.split(':')[2], a[k]['candidate']['fixture_id'], a[k]['candidate']['source_snapshot_id']))
with psycopg.connect(os.environ['DATABASE_URL']) as c:
    start = c.execute("SELECT clock_timestamp()").fetchone()[0]
    try:
        for prov, native, twin, snap in chain:
            s = OperationalProviderSync(c, root, provider_code=prov)
            s.preview_reviewed_mapping(native, uuid.UUID(twin), source_snapshot_id=uuid.UUID(snap))
            s.apply_reviewed_mapping(native, uuid.UUID(twin), source_snapshot_id=uuid.UUID(snap))
            print("OK", prov, native, "->", twin)
        print(c.execute("""SELECT p.code||':'||m.provider_team_id, m.effective_team_id::text FROM football.product_effective_team_mappings m JOIN football.providers p ON p.id=m.provider_id WHERE m.valid_from>=%s""",(start,)).fetchall())
        print(c.execute("SELECT fixture_id::text, home_goals, away_goals, source_provider_code FROM football.product_team_match_history WHERE fixture_id IN ('98c296ef-4111-5547-b54e-003b16842948','43b7ef48-7b77-5940-a160-43a14b00808f','4358e118-1f69-53c1-8aab-a27df0a10a60','20a9d692-30f5-5b00-87fe-8a837b1ac289')").fetchall())
    except Exception as e:
        print("ERROR", type(e).__name__, str(e)[:400])
    finally:
        c.rollback(); print("rolled back")
