from scripts.v3_census import statement_writes

TABLES = {"fixtures", "work_items"}


def test_writer_scan_counts_only_known_football_tables() -> None:
    source = """
    INSERT INTO football.fixtures (id) VALUES ($1);
    UPDATE work_items SET state = 'done';
    -- update the cache before returning
    DELETE FROM football.unknown_table;
    COPY football.fixtures FROM STDIN;
    """
    assert statement_writes(source, TABLES) == {
        ("INSERT", "fixtures"),
        ("UPDATE", "work_items"),
        ("COPY", "fixtures"),
    }
