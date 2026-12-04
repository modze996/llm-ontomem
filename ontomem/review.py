"""Interactive quarantine review. `ask` and `say` are injected so the loop is testable without a terminal."""

from collections.abc import Callable

from ontomem.gate import Gate

LABELS = {"d": "discard", "r": "replace", "m": "merge", "n": "new entity", "s": "skip", "q": "quit"}


def run_review(gate: Gate, ask: Callable[[str], str], say: Callable[[str], None], scope: str | None = None) -> dict:
    summary = {"discarded": 0, "replaced": 0, "merged": 0, "new": 0, "skipped": 0}
    items = [i for i in gate.store.quarantine() if scope is None or i.scope == scope]
    if not items:
        say("No pending quarantine items.")
        return summary

    for number, item in enumerate(items, 1):
        t = gate.triple_of(item)
        pin = gate.store.get_fact(item.conflicting_fact_id) if item.conflicting_fact_id else None
        pin = pin if pin is not None and pin.tier == "pinned" else None
        say(f"\n[{number}/{len(items)}] {t.subject} {t.predicate} {t.object}   scope={item.scope}   kind={item.kind}")
        say(f"  {item.message}")
        if pin is not None:
            say(f"  pinned fact #{pin.id} ({pin.scope}): {pin.subject} {pin.predicate} {pin.object}")

        options = ["d"]
        if item.kind == "conflicting_value" and pin is not None:
            options.append("r")
        if gate.duplicate_candidates(item) is not None:
            options += ["m", "n"]
        options += ["s", "q"]
        say("  actions: " + "  ".join(f"({key}) {LABELS[key]}" for key in options))

        while True:
            choice = ask("> ").strip().lower()
            if choice not in options:
                say(f"  '{choice}' is not available for this item")
                continue
            if choice == "q":
                return summary
            if choice == "s":
                summary["skipped"] += 1
                break
            if choice == "d":
                gate.resolve(item.id, "discard")
                summary["discarded"] += 1
                break
            if choice == "r":
                say(f"  Replace pinned '{pin.subject} {pin.predicate} {pin.object}' in scope {pin.scope} "
                    f"with '{t.subject} {t.predicate} {t.object}'?")
                if ask("  type 'yes' to confirm: ").strip().lower() != "yes":
                    say("  cancelled")
                    continue
                result = gate.resolve(item.id, "replace")
                if result.status == "rejected":
                    say(f"  rejected: {result.message}")
                    continue
                summary["replaced"] += 1
                break
            name, candidates = gate.duplicate_candidates(item)
            if choice == "n":
                gate.resolve(item.id, "new")
                summary["new"] += 1
                break
            candidate = candidates[0]
            if len(candidates) > 1:
                say(f"  '{name}' may be: " + "  ".join(f"({i}) {c}" for i, c in enumerate(candidates, 1)))
                picked = ask("  merge into number: ").strip()
                if not picked.isdigit() or not 1 <= int(picked) <= len(candidates):
                    say("  cancelled")
                    continue
                candidate = candidates[int(picked) - 1]
            gate.resolve(item.id, "merge", candidate=candidate)
            summary["merged"] += 1
            break
    say(f"\nDone: {summary}")
    return summary
