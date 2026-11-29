"""R08_ID follow-up: the scoped worker maintains native identity state through the
owner-defined routine even without a write grant on the state table (the operating
state after #614, whose tables did not exist when the roles were provisioned)."""

from __future__ import annotations

import psycopg

from tests.integration.test_v3_roles import URL, _connect, _role, provisioned

__all__ = ["provisioned"]


def test_worker_refreshes_identity_state_without_a_table_grant(
    provisioned: dict[str, str],
) -> None:
    worker_role = _role("matchforge_worker")
    with psycopg.connect(URL, autocommit=True) as admin:
        admin.execute(
            f'REVOKE INSERT, UPDATE, DELETE ON football.native_identity_states FROM "{worker_role}"'
        )
    try:
        with _connect("matchforge_worker", provisioned) as worker:
            # Before the fix this raised "permission denied for table native_identity_states",
            # which made every FotMob mapping-decision insert fail.
            worker.execute(
                "SELECT football.refresh_native_identity_state('fotmob', 'r08id-definer-probe')"
            )
    finally:
        with psycopg.connect(URL, autocommit=True) as admin:
            admin.execute(
                "DELETE FROM football.native_identity_states "
                "WHERE provider_match_id='r08id-definer-probe'"
            )
            grant = "GRANT INSERT, UPDATE, DELETE ON football.native_identity_states TO"
            admin.execute(f'{grant} "{worker_role}"')
