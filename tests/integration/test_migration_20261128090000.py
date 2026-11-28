"""The owner-defined read model refresh is the only refresh path a non-owner gets."""

from __future__ import annotations

from typing import Any

from psycopg import Connection

from tests.integration.test_fixture_read_model import projection

__all__ = ["projection"]


def test_refresh_function_is_a_private_security_definer_that_builds_the_projection(
    projection: tuple[Connection[Any], Any, Any],
) -> None:
    connection, _, _ = projection
    definer, public = connection.execute(
        """SELECT p.prosecdef,
                  has_function_privilege('public', p.oid, 'EXECUTE')
             FROM pg_proc p WHERE p.oid='football.refresh_fixture_read_model()'::regprocedure"""
    ).fetchone() or (None, None)
    assert (definer, public) == (True, False)
    with connection.transaction(force_rollback=True):
        connection.execute("SELECT football.refresh_fixture_read_model()")
        assert connection.execute(
            "SELECT relispopulated FROM pg_class WHERE oid='football.fixture_read_model'::regclass"
        ).fetchone() == (True,)
