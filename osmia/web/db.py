"""Read-only database access for the dashboard.

DuckDB allows one writer process. In live mode the scheduler (`--run`) owns the
database, so the dashboard reads OSMIA_HOME/snapshot.duckdb, a copy the
scheduler refreshes every few minutes (backup.run_snapshot). In demo mode
nothing writes, so the dashboard reads the main file directly.
"""
from contextlib import contextmanager
from pathlib import Path

import duckdb

from .. import config


def snapshot_path() -> Path:
    return Path(config.OSMIA_HOME) / 'snapshot.duckdb'


@contextmanager
def read_conn():
    """Yield a read-only connection: the main DB if it can be opened, else the snapshot."""
    con = None
    try:
        con = duckdb.connect(config.DB_PATH, read_only=True)
    except duckdb.Error:
        snap = snapshot_path()
        if not snap.exists():
            raise
        con = duckdb.connect(str(snap), read_only=True)
    try:
        yield con
    finally:
        con.close()
