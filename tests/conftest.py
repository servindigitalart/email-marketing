"""
Shared test fixtures — inject a mock Supabase client so tests don't
need a live Supabase connection.
"""
import pytest
from unittest.mock import MagicMock
import core.database as _db_module


def _make_mock_client():
    """Supabase-like mock that chains .from_/.table/.select/... returning empty data."""
    execute = MagicMock(return_value=MagicMock(data=[], count=0))
    chain = MagicMock()
    chain.execute = execute
    for method in ("eq", "in_", "order", "limit", "range", "single",
                   "select", "insert", "update", "delete", "upsert",
                   "neq", "gte", "lte", "gt", "lt", "contains", "match"):
        getattr(chain, method).__class__ = MagicMock
        setattr(chain, method, MagicMock(return_value=chain))
    chain.execute = execute

    sb = MagicMock()
    sb.from_ = MagicMock(return_value=chain)
    sb.table = MagicMock(return_value=chain)
    return sb


@pytest.fixture(autouse=True)
def mock_supabase_client():
    """Replace the cached Supabase client for every test, then restore it."""
    original = _db_module._client
    _db_module._client = _make_mock_client()
    yield
    _db_module._client = original
