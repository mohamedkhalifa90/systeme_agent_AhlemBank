"""Unit tests for the psycopg connection-string conversion used by
AsyncPostgresSaver (checkpoints must not receive SQLAlchemy driver URLs).
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.agents.checkpoints import _psycopg_conn_string


def test_strips_psycopg_driver_suffix() -> None:
    assert (
        _psycopg_conn_string("postgresql+psycopg://u:p@h:5432/db")
        == "postgresql://u:p@h:5432/db"
    )


def test_preserves_percent_encoded_credentials() -> None:
    url = "postgresql+psycopg://user%40dom:p%40ss%3Aword@h/db"
    assert _psycopg_conn_string(url) == "postgresql://user%40dom:p%40ss%3Aword@h/db"


def test_plain_postgresql_url_unchanged() -> None:
    url = "postgresql://user:p@h:5432/db"
    assert _psycopg_conn_string(url) == url


def test_postgres_scheme_unchanged() -> None:
    url = "postgres://user:p@h/db"
    assert _psycopg_conn_string(url) == url


def test_other_driver_suffix_rewritten_to_base_scheme() -> None:
    # e.g. postgresql+asyncpg — psycopg gets a plain postgresql:// URI.
    assert (
        _psycopg_conn_string("postgresql+asyncpg://u:p@h/db")
        == "postgresql://u:p@h/db"
    )


def test_non_postgres_url_untouched() -> None:
    url = "sqlite+aiosqlite:///./test.db"
    assert _psycopg_conn_string(url) == url


def test_no_scheme_untouched() -> None:
    assert _psycopg_conn_string("host=localhost dbname=x") == "host=localhost dbname=x"
