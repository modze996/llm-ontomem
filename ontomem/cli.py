"""`python -m ontomem review`: a thin wrapper that wires run_review to the terminal."""

import argparse

from ontomem.home import open_gate
from ontomem.review import run_review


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

    run_review(open_gate(args.home), ask, print, args.scope)
    return 0
