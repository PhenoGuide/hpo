from psycopg.rows import dict_row

from core.db import connect


def test_a_lent_connection_gets_tuples_after_a_dict_row_borrower():
    with connect(row_factory=dict_row) as conn:
        assert conn.execute("SELECT 1 AS one").fetchone() == {"one": 1}
    with connect() as conn:
        assert conn.execute("SELECT 1 AS one").fetchone() == (1,)


def test_an_error_rolls_the_block_back():
    try:
        with connect() as conn:
            conn.execute("CREATE TEMP TABLE pool_probe (x int)")
            raise RuntimeError
    except RuntimeError:
        pass
    with connect() as conn:
        assert conn.execute("SELECT to_regclass('pg_temp.pool_probe')").fetchone() == (None,)
