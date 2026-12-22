"""Database connection.   python -m server.db   creates or updates the tables."""
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from server import config


def connect():
    if not config.DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not set. Copy .env.example to .env and fill it in.")
    # prepare_threshold=None: Neon's pooled connections don't support prepared statements
    return psycopg.connect(config.DATABASE_URL, row_factory=dict_row, prepare_threshold=None,
                           connect_timeout=10)


def create_tables(conn):
    conn.execute((Path(__file__).parent / "schema.sql").read_text())


def to_vector(numbers):
    """pgvector reads vectors as text like [0.1,0.2]."""
    return "[" + ",".join(str(n) for n in numbers) + "]"


if __name__ == "__main__":
    with connect() as conn:
        create_tables(conn)
    print("tables are up to date")
