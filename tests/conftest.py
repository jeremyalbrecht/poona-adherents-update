"""Shared fixtures: the cashier database.

The schema belongs to augny-cashier (drizzle/ migrations). Its e2e suite
already serves those migrations from an in-memory Postgres (PGlite) over the
wire protocol; the tests here start the same server, so the SQL in
function/db.py runs against the real tables, constraints and enums.
"""

import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

CASHIER = Path(os.environ.get("CASHIER_REPO", Path(__file__).resolve().parents[2] / "augny-cashier"))


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def cashier_dsn():
    fake_db = CASHIER / "e2e" / "fake-db.mjs"
    if not fake_db.exists() or not shutil.which("node"):
        pytest.skip(f"needs node and the cashier repo with its node_modules ({fake_db})")
    port = _free_port()
    script = (f"const m = await import({str(fake_db.as_uri())!r}); "
              f"await m.startDb({port}); console.log('ready');")
    proc = subprocess.Popen(["node", "--input-type=module", "-e", script],
                            cwd=CASHIER, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    deadline = time.time() + 60
    while time.time() < deadline:
        line = proc.stdout.readline()
        if "ready" in line:
            break
        if proc.poll() is not None:
            pytest.fail(f"cashier database failed to start: {proc.stderr.read()}")
    else:
        proc.kill()
        pytest.fail("cashier database did not start within 60 s")
    yield f"postgresql://postgres:postgres@127.0.0.1:{port}/postgres?sslmode=disable"
    proc.terminate()
    proc.wait(timeout=10)


@pytest.fixture
def cashier_db(cashier_dsn):
    """A fresh, empty database with the 2025-2026 season. Returns a connection factory."""
    import psycopg

    def connect():
        return psycopg.connect(cashier_dsn, prepare_threshold=None, autocommit=False)

    with connect() as conn, conn.cursor() as cur:
        # Everything, as the cashier's e2e reset does: the journal guards
        # forbid deleting entries, so they are off for the truncate only.
        cur.execute("select tablename from pg_tables where schemaname = 'public'")
        tables = ", ".join(f'public."{t}"' for (t,) in cur.fetchall())
        cur.execute("alter table journal_lines disable trigger user; "
                    "alter table journal_entries disable trigger user")
        cur.execute(f"truncate {tables} restart identity cascade")
        cur.execute("alter table journal_entries enable trigger user; "
                    "alter table journal_lines enable trigger user")
        cur.execute("insert into seasons (id, starts_on, ends_on) values ('2025-2026', '2025-09-01', '2026-08-31')")
    return connect


def query(connect, sql, params=()):
    with connect() as conn, conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()
