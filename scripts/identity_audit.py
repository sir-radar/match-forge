"""Run the identity audit on the operating database through its read-only agent path."""

from __future__ import annotations

from football.identity.audit import QUERIES, exported_sql, print_report, read_exported

from scripts.operating_access import run_sql

TIMEOUT_SECONDS = 300
ROW_LIMIT = 1  # each export is one row


def main() -> int:
    texts = {
        name: run_sql(exported_sql(sql), TIMEOUT_SECONDS, ROW_LIMIT)
        for name, (sql, _) in QUERIES.items()
    }
    print_report(*read_exported(texts))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
