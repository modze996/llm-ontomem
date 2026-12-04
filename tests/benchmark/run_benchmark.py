"""Runs the gate benchmark and prints one line per metric group plus every failing case.

    .venv/bin/python -m tests.benchmark.run_benchmark

Targets are hard: every group must be 100% (false_rejection 100% means 0% valid writes rejected).
Exit code 1 if any case fails. Cases run in parallel processes (each write costs a HermiT run).
"""

import sys
import tempfile
import traceback
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from ontomem.gate import Gate
from ontomem.ontology import build_core
from ontomem.store import Store
from tests.benchmark.cases import CASES

GROUPS = {
    "conflict_catch": "conflict catch rate",
    "false_rejection": "valid writes accepted (0% false rejection)",
    "supersede_correctness": "supersede correctness",
    "duplicate_handling": "duplicate handling",
    "tier_honesty": "tier honesty",
    "scope_isolation": "scope isolation",
}


def run_case(index: int) -> tuple[int, bool, str]:
    case = CASES[index]
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        try:
            store = Store(tmp / "mem.db")
            ok = case.run(Gate(store, build_core(tmp / "core.owl")), store)
            return index, bool(ok), "" if ok else "returned False"
        except Exception:
            return index, False, traceback.format_exc(limit=3)


def main() -> int:
    results: dict[int, tuple[bool, str]] = {}
    with ProcessPoolExecutor() as pool:
        for index, ok, detail in pool.map(run_case, range(len(CASES))):
            results[index] = (ok, detail)

    by_group: dict[str, list[int]] = defaultdict(list)
    for index, case in enumerate(CASES):
        by_group[case.group].append(index)

    print(f"{'metric':45} {'passed':>8}  target")
    failed = False
    for group, label in GROUPS.items():
        indexes = by_group[group]
        passed = sum(results[i][0] for i in indexes)
        failed |= passed != len(indexes)
        print(f"{label:45} {passed:>3}/{len(indexes):<4} 100%  {'OK' if passed == len(indexes) else 'FAIL'}")
    for index, (ok, detail) in sorted(results.items()):
        if not ok:
            print(f"\nFAILED [{CASES[index].group}] {CASES[index].name}\n{detail}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
