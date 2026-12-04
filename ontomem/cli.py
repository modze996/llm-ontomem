"""`python -m ontomem review`: a thin wrapper that wires run_review to the terminal."""

import argparse
from pathlib import Path

from ontomem.gate import Gate
from ontomem.ontology import build_core
from ontomem.review import run_review
from ontomem.store import Store


def ask(prompt: str) -> str:
    try:
        return input(prompt)
    except EOFError:
        return "q"  # closed stdin means stop, never loop forever


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ontomem")
    commands = parser.add_subparsers(dest="command", required=True)
    review = commands.add_parser("review", help="resolve quarantined writes one at a time")
    review.add_argument("--home", default="~/.ontomem", help="folder with mem.db and core.owl (default: ~/.ontomem)")
    review.add_argument("--scope", help="only review items of this scope, e.g. global or project:foo")
    args = parser.parse_args(argv)

    home = Path(args.home).expanduser()
    home.mkdir(parents=True, exist_ok=True)
    ontology = home / "core.owl"
    if not ontology.exists():
        build_core(ontology)
    run_review(Gate(Store(home / "mem.db"), str(ontology)), ask, print, args.scope)
    return 0
