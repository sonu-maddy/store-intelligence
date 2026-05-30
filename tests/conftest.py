"""
conftest.py — Shared pytest fixtures for Store Intelligence test suite.
"""

import os
import sys
import pytest

# Make app module importable from tests directory
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../app"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../pipeline"))

# Use a dedicated test database
os.environ["DB_PATH"] = "/tmp/test_store_intelligence.db"


@pytest.fixture(scope="session", autouse=True)
def setup_test_env():
    """Ensure test environment is configured."""
    os.makedirs("/tmp", exist_ok=True)
    yield


@pytest.fixture(autouse=True)
def reset_database():
    """Clean database before every test for isolation."""
    db_path = os.environ.get("DB_PATH", "/tmp/test_store_intelligence.db")
    if os.path.exists(db_path):
        os.remove(db_path)

    # Re-import and reinitialise after removal
    import importlib
    try:
        import database
        importlib.reload(database)
        database.init_db()
    except ImportError:
        pass

    yield

    if os.path.exists(db_path):
        os.remove(db_path)
