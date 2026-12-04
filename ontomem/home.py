"""Opens the memory in a home folder (mem.db plus core.owl), creating the ontology file on first use."""

from pathlib import Path

from ontomem.gate import Gate
from ontomem.ontology import build_core
from ontomem.store import Store


def open_gate(home: str | Path) -> Gate:
    home = Path(home).expanduser()
    home.mkdir(parents=True, exist_ok=True)
    ontology = home / "core.owl"
    if not ontology.exists():
        build_core(ontology)
    return Gate(Store(home / "mem.db"), str(ontology))
