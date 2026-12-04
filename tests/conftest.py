import pytest

from ontomem.gate import Gate
from ontomem.ontology import build_core
from ontomem.store import Store


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "mem.db")


@pytest.fixture
def gate(store, tmp_path):
    return Gate(store, build_core(tmp_path / "core.owl"))
