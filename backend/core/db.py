"""Postgres connections, lent from one pool per process (core/db.toml).

Each new TLS connection to the shared Railway database costs ~0.5 s; opening a case alone used to open five. A lent
connection is checked with one empty round trip before use (a connection the network dropped while idle is replaced),
commits when the block ends and rolls back on error, like `psycopg.connect` as a context manager. `autocommit=True`
callers (migrate, embed: long one-off scripts) get a connection of their own.
"""

import atexit
import os
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from functools import cache
from pathlib import Path

import psycopg
from psycopg.rows import RowFactory, tuple_row
from psycopg_pool import ConnectionPool

CONFIG = tomllib.loads(Path(__file__).with_name("db.toml").read_text())


def _reset(conn: psycopg.Connection) -> None:
    """A borrower may have set its own row factory; the next one gets tuples again."""
    conn.row_factory = tuple_row


@cache
def pool() -> ConnectionPool:
    p = ConnectionPool(os.environ["DATABASE_URL"], min_size=CONFIG["min_size"], max_size=CONFIG["max_size"],
                       max_idle=CONFIG["max_idle_seconds"], timeout=CONFIG["wait_timeout_seconds"],
                       check=ConnectionPool.check_connection, reset=_reset, name="db", open=True)
    atexit.register(p.close)
    return p


@contextmanager
def connect(row_factory: RowFactory | None = None, autocommit: bool = False) -> Iterator[psycopg.Connection]:
    if autocommit:
        with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
            yield conn
        return
    with pool().connection() as conn:
        if row_factory is not None:
            conn.row_factory = row_factory
        yield conn
