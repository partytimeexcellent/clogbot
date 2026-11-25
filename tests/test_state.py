from datetime import datetime

from clogbot.state import HISTORY_LIMIT, StateStore


async def test_save_and_load(tmp_path):
    store = StateStore(tmp_path / "state.json")
    store.record("eco", when=datetime(2026, 1, 1, 9), result="printed", reason="printed", trigger="schedule", job_id=5)
    await store.save()
    again = StateStore(tmp_path / "state.json")
    again.load()
    s = again.get("eco")
    assert s.last_success == "2026-01-01T09:00:00"
    assert s.history[0].job_id == 5
    assert not (tmp_path / "state.json.tmp").exists()


def test_history_is_capped(tmp_path):
    store = StateStore(tmp_path / "state.json")
    for i in range(HISTORY_LIMIT + 20):
        store.record("eco", when=datetime(2026, 1, 1), result="printed", reason="printed", trigger="schedule", job_id=i)
    h = store.get("eco").history
    assert len(h) == HISTORY_LIMIT
    assert h[-1].job_id == HISTORY_LIMIT + 19


def test_broken_state_file_is_kept_aside(tmp_path):
    (tmp_path / "state.json").write_text("{not json")
    store = StateStore(tmp_path / "state.json")
    store.load()
    assert store.printers == {}
    assert (tmp_path / "state.json.broken").exists()
