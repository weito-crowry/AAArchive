import sqlite3
from pathlib import Path

import pytest


@pytest.mark.integration
@pytest.mark.parametrize("case_id", range(12))
def test_each_test_keeps_sqlite_state_in_its_tmp_path(
    tmp_path: Path, worker_id: str, case_id: int
) -> None:
    database_path = tmp_path / "isolated.sqlite3"

    with sqlite3.connect(database_path) as connection:
        connection.execute("CREATE TABLE work_state (case_id TEXT, worker_id TEXT)")
        connection.execute(
            "INSERT INTO work_state VALUES (?, ?)",
            (f"case-{case_id}", worker_id),
        )
        rows = connection.execute("SELECT case_id, worker_id FROM work_state").fetchall()

    assert database_path.parent == tmp_path
    assert rows == [(f"case-{case_id}", worker_id)]
