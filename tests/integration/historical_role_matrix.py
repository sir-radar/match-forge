"""Limit role fixture setup to the schema loaded by a historical migration test."""

from typing import Any

from psycopg import Connection

from scripts import v3_roles


def historical_role_matrix(connection: Connection[Any]) -> dict[str, Any]:
    matrix = v3_roles.load_matrix()
    existing_tables = {
        name
        for (name,) in connection.execute(
            "SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname = %s",
            (v3_roles.SCHEMA,),
        )
    }
    matrix["tables"] = {
        name: entry for name, entry in matrix["tables"].items() if name in existing_tables
    }
    return matrix
