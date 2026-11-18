"""Mapping refresh triggers preserve work on real changes and ignore sightings."""

from uuid import UUID

import psycopg
from football.product.external_predictions import import_predictions

from tests.integration.test_external_prediction_recovery import selection
from tests.integration.test_live_context import FIXTURE, KICKOFF, PROVIDER, SNAPSHOT, _seed_fixture
from tests.integration.test_team_identity_correction import isolated_database


def generation(connection: psycopg.Connection[object], prediction: UUID) -> int:
    row = connection.execute(
        "SELECT generation FROM football.external_prediction_refresh_work WHERE prediction_id=%s",
        (prediction,),
    ).fetchone()
    assert row is not None and isinstance(row[0], int)
    return row[0]


def test_mapping_writes_enqueue_and_roll_back_with_the_mapping() -> None:
    with isolated_database() as url, psycopg.connect(url) as connection:
        _seed_fixture(connection)
        connection.commit()
        # Use a retained fixture reference so the DELETE trigger can find the prediction.
        assert (
            import_predictions(
                connection,
                (selection(fixture_reference_url="https://example.test/fixture-native"),),
                collected_at=KICKOFF,
            )
            == 1
        )
        row = connection.execute(
            "SELECT prediction_id FROM football.external_predictions "
            "WHERE source_code='manual_import'"
        ).fetchone()
        assert row is not None and isinstance(row[0], UUID)
        prediction = row[0]
        before = generation(connection, prediction)
        mapping = connection.execute(
            """INSERT INTO football.match_provider_mappings
               (match_id,provider_id,provider_match_id,first_seen_at,last_seen_at,
                mapping_method,mapping_confidence,source_snapshot_id)
               VALUES (%s,%s,'fixture-native',%s,%s,'manual',1,%s) RETURNING id""",
            (FIXTURE, PROVIDER, KICKOFF, KICKOFF, SNAPSHOT),
        ).fetchone()
        assert mapping is not None
        inserted = generation(connection, prediction)
        assert inserted > before
        connection.commit()

        connection.execute(
            "UPDATE football.match_provider_mappings SET last_seen_at=last_seen_at+interval '1h' "
            "WHERE id=%s",
            mapping,
        )
        assert generation(connection, prediction) == inserted
        connection.commit()

        connection.execute(
            "UPDATE football.match_provider_mappings SET mapping_confidence=0.99 WHERE id=%s",
            mapping,
        )
        assert generation(connection, prediction) > inserted
        connection.rollback()
        assert generation(connection, prediction) == inserted
        assert connection.execute(
            "SELECT mapping_confidence FROM football.match_provider_mappings WHERE id=%s", mapping
        ).fetchone() == (1.0,)

        connection.execute("DELETE FROM football.match_provider_mappings WHERE id=%s", mapping)
        assert generation(connection, prediction) > inserted
        connection.rollback()
        assert generation(connection, prediction) == inserted
        assert (
            connection.execute(
                "SELECT id FROM football.match_provider_mappings WHERE id=%s", mapping
            ).fetchone()
            == mapping
        )
