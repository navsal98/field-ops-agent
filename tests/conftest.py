import pytest

from field_ops_agent.connectors import SqliteCMMS
from field_ops_agent.seed import build_database


@pytest.fixture
def db(tmp_path):
    return build_database(tmp_path / "cmms.db")


@pytest.fixture
def system(db):
    return SqliteCMMS(db)


@pytest.fixture(autouse=True)
def no_api_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
