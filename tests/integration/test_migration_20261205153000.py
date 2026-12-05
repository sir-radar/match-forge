"""The first owner-approved official-source activation admits its provider.

docs/architecture/provider-integrity-center.md, PR 8. The previous build never calls
official_source_admin_admit_provider(); after the migration the routine registers
official_<publisher>, raises it once from NEW_PROVIDER and refuses non-activations
and activations without an owner event.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import psycopg
import pytest
from psycopg import Connection

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261205091210"
VERSION = "20261205153000"
ADMIT = "SELECT football.official_source_admin_admit_provider(%s,%s,%s,%s)"


def _owner_event(connection: Connection[Any], publisher: str, scope: str, to: str) -> None:
    connection.execute(
        """INSERT INTO football.official_source_events
               (publisher_code, scope_code, action, from_status, to_status, actor, reason)
           VALUES (%s,%s,'ADMIT','EXTRACTABLE',%s,'OWNER','owner activation')""",
        (publisher, scope, to),
    )


def _trust(connection: Connection[Any], code: str) -> list[tuple[Any, ...]]:
    return connection.execute(
        """SELECT state, canonical_level, model_input_level, cause
             FROM football.provider_admission_decisions
            WHERE provider_code=%s AND kind='TRUST' AND scope_kind='PROVIDER'
            ORDER BY control_seq""",
        (code,),
    ).fetchall()


def test_owner_activation_admits_official_provider_across_migration() -> None:
    publisher = f"p{uuid4().hex[:12]}"
    code = f"official_{publisher}"
    with isolated_database(PREVIOUS) as url, psycopg.connect(url) as connection:
        connection.execute(
            """INSERT INTO football.official_source_publishers
                   (publisher_code,publisher_name,region,website,canonical_domain,origin)
               VALUES (%s,'Example FA','EUROPE','https://example-fa.org/','example-fa.org',
                       'ADMIN')""",
            (publisher,),
        )
        assert connection.execute(
            "SELECT to_regprocedure("
            "'football.official_source_admin_admit_provider(text,text,text,uuid)')"
        ).fetchone() == (None,)
        connection.commit()

        _migrate(url, "up-to", VERSION)

        # A pause is not an activation; an activation needs its owner event.
        with pytest.raises(psycopg.Error) as paused, connection.transaction():
            connection.execute(ADMIT, (publisher, "womens", "PAUSED", uuid4()))
        assert paused.value.sqlstate == "22023"
        with pytest.raises(psycopg.Error) as missing, connection.transaction():
            connection.execute(ADMIT, (publisher, "womens", "ADMITTED", uuid4()))
        assert missing.value.sqlstate == "MFP03"

        _owner_event(connection, publisher, "womens", "ADMITTED")
        row = connection.execute(ADMIT, (publisher, "womens", "ADMITTED", uuid4())).fetchone()
        assert row is not None and row[0] is not None
        assert _trust(connection, code)[-1] == ("CONDITIONAL", "FULL", "FULL", "OPERATIONAL")

        # A later activation records no further decision.
        before = len(_trust(connection, code))
        _owner_event(connection, publisher, "mens", "ENABLED")
        assert connection.execute(
            ADMIT, (publisher, "mens", "ENABLED", uuid4())
        ).fetchone() == (None,)
        assert len(_trust(connection, code)) == before
        connection.commit()
