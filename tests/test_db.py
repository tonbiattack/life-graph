from __future__ import annotations

import threading

from app.db import get_conn, init_db


def test_connection_can_be_closed_from_another_thread(tmp_path):
    """FastAPI resolves a sync dependency and finalizes it in different threads."""
    path = tmp_path / "threads.db"
    init_db(path)
    conn = get_conn(path)
    assert conn.execute("SELECT 1").fetchone()[0] == 1

    worker = threading.Thread(target=conn.close)
    worker.start()
    worker.join(timeout=5)
    assert not worker.is_alive()
