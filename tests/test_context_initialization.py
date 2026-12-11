from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from praxismesh.context import ContextEngine
from praxismesh.core.store import Store


def _context_columns(store):
    return [row[1] for row in store.connection.execute("PRAGMA table_info(contexts)")]


def test_first_context_initialization_adds_updated_at_and_persists(tmp_path):
    home = tmp_path / "data"
    with Store(home) as store:
        assert "updated_at" not in _context_columns(store)
        ContextEngine(store)
        assert _context_columns(store).count("updated_at") == 1

    with Store(home) as reopened:
        assert _context_columns(reopened).count("updated_at") == 1


def test_existing_context_schema_is_read_only_with_query_only(tmp_path):
    with Store(tmp_path / "data") as store:
        ContextEngine(store)
        store.connection.execute("PRAGMA query_only=ON")
        ContextEngine(store)
        assert _context_columns(store).count("updated_at") == 1


def test_existing_context_schema_does_not_need_a_write_lock(tmp_path):
    with Store(tmp_path / "data") as initialized:
        ContextEngine(initialized)
        with Store(initialized.home) as holder, Store(initialized.home) as reader, holder.transaction():
            reader.connection.execute("PRAGMA busy_timeout=200")
            ContextEngine(reader)


def test_context_initialization_inside_callers_transaction(tmp_path):
    with Store(tmp_path / "data") as store:
        ContextEngine(store)
        with store.transaction() as db:
            ContextEngine(store)
            assert db.in_transaction


def test_schema_initialization_rolls_back_with_callers_transaction(tmp_path):
    with Store(tmp_path / "data") as store:
        with pytest.raises(RuntimeError, match="rollback sentinel"), store.transaction():
            ContextEngine(store)
            assert "updated_at" in _context_columns(store)
            raise RuntimeError("rollback sentinel")

        assert "updated_at" not in _context_columns(store)
        ContextEngine(store)
        assert _context_columns(store).count("updated_at") == 1


def test_concurrent_first_context_initialization_is_serialized(tmp_path):
    home = tmp_path / "data"
    with Store(home):
        pass
    ready = Barrier(3)

    def initialize(_):
        with Store(home) as store:
            ready.wait(timeout=10)
            ContextEngine(store)
            return _context_columns(store).count("updated_at")

    with ThreadPoolExecutor(max_workers=3) as workers:
        counts = list(workers.map(initialize, range(3)))

    assert counts == [1, 1, 1]
    with Store(home) as store:
        assert _context_columns(store).count("updated_at") == 1
