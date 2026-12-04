"""Fuzz test for the headline invariant: after any write sequence, pinned facts are untouched and
nothing current contradicts a pin. Deterministic per seed. Each write costs a HermiT run (~2 s), so the
default is small; scale with ONTOMEM_FUZZ_SEEDS / ONTOMEM_FUZZ_STEPS."""

import os
import random

import pytest

from ontomem.gate import Gate, Triple
from ontomem.ontology import build_core
from ontomem.store import Store

PERSONS, ORGS, PROJECTS, LANGS = ["Markus", "Alice", "Bob"], ["BTC", "Acme", "Initech"], ["Apollo", "Gemini"], ["Python", "Rust"]
SCOPES = ["global", "project:a", "project:b"]
SINGLE_VALUED = {"employer", "primaryLanguage", "hasLead"}  # at most one value per subject (functional or max 1)


def random_triple(rng: random.Random) -> Triple:
    kind = rng.choice(["employer", "primaryLanguage", "hasLead", "worksOn"])
    if kind == "employer":
        return Triple(rng.choice(PERSONS), "employer", rng.choice(ORGS))
    if kind == "primaryLanguage":
        return Triple(rng.choice(PERSONS), "primaryLanguage", rng.choice(LANGS))
    if kind == "hasLead":
        return Triple(rng.choice(PROJECTS), "hasLead", rng.choice(PERSONS))
    return Triple(rng.choice(PERSONS), "worksOn", rng.choice(PROJECTS))


def all_current(store: Store) -> dict[int, object]:
    return {f.id: f for scope in SCOPES for f in store.recall(scope)}


def contradicts(pin, fact) -> bool:
    """`fact` contradicts `pin` when `pin` binds fact's scope, they share subject and a single-valued predicate."""
    binds = pin.scope == "global" or pin.scope == fact.scope
    return (
        binds and fact.id != pin.id and fact.subject_id == pin.subject_id
        and fact.predicate == pin.predicate and pin.predicate in SINGLE_VALUED and fact.object != pin.object
    )


def check_invariant(store: Store, pinned_ever: dict[int, tuple], step: int, log: list[str]) -> None:
    current = all_current(store)
    for fact_id, values in pinned_ever.items():
        fact = current.get(fact_id)
        assert fact is not None and (fact.subject, fact.predicate, fact.object, fact.tier) == values, (
            f"pinned fact {fact_id} {values} changed or disappeared at step {step}\n" + "\n".join(log)
        )
    pins = [f for f in current.values() if f.tier == "pinned"]
    for pin in pins:
        for fact in current.values():
            assert not contradicts(pin, fact), (
                f"{fact.scope} fact {fact.subject} {fact.predicate} {fact.object} contradicts pin "
                f"{pin.scope} {pin.subject} {pin.predicate} {pin.object} at step {step}\n" + "\n".join(log)
            )


@pytest.mark.parametrize("seed", range(int(os.environ.get("ONTOMEM_FUZZ_SEEDS", "3"))))
def test_pinned_truth_is_never_overwritten_or_contradicted(tmp_path, seed):
    rng = random.Random(seed)
    store = Store(tmp_path / "mem.db")
    gate = Gate(store, build_core(tmp_path / "core.owl"))
    pinned_ever: dict[int, tuple] = {}
    log: list[str] = []

    for step in range(int(os.environ.get("ONTOMEM_FUZZ_STEPS", "12"))):
        roll = rng.random()
        current = all_current(store)
        pins = [f for f in current.values() if f.tier == "pinned"]
        unpinned = [f for f in current.values() if f.tier != "pinned"]
        if roll < 0.15 and unpinned:
            fact = rng.choice(unpinned)
            result = gate.pin(fact.id)
            log.append(f"pin {fact.scope} {fact.subject} {fact.predicate} {fact.object} -> {result.status}")
            if result.status == "pinned":
                pinned_ever[fact.id] = (fact.subject, fact.predicate, fact.object, "pinned")
        elif roll < 0.30 and pins:
            # injected conflict: same subject and predicate as a pin, different value
            pin = rng.choice(pins)
            pool = {"employer": ORGS, "primaryLanguage": LANGS, "hasLead": PERSONS}.get(pin.predicate, ORGS)
            other = rng.choice([v for v in pool if v != pin.object] or pool)
            scope = rng.choice(SCOPES) if pin.scope == "global" else pin.scope
            out = gate.remember([Triple(pin.subject, pin.predicate, other)], scope=scope)[0]
            log.append(f"conflict {scope} {pin.subject} {pin.predicate} {other} -> {out.status}")
        elif roll < 0.45 and any(f.predicate in SINGLE_VALUED for f in current.values()):
            # divergence: same subject and predicate as an existing fact, other value, other scope; then pin
            # the global one (or a random one), so a pin lands on a store that already disagrees with it
            base = rng.choice([f for f in current.values() if f.predicate in SINGLE_VALUED])
            pool = {"employer": ORGS, "primaryLanguage": LANGS, "hasLead": PERSONS}[base.predicate]
            other = rng.choice([v for v in pool if v != base.object])
            scope = rng.choice([s for s in SCOPES if s != base.scope])
            out = gate.remember([Triple(base.subject, base.predicate, other)], scope=scope)[0]
            log.append(f"diverge {scope} {base.subject} {base.predicate} {other} (vs {base.scope} {base.object}) -> {out.status}")
            if out.fact_id and rng.random() < 0.7:
                target = out.fact_id if scope == "global" or base.scope != "global" else base.id
                target_fact = all_current(store).get(target)
                if target_fact is not None and target_fact.tier != "pinned":
                    result = gate.pin(target)
                    log.append(f"  pin {target_fact.scope} {target_fact.object} -> {result.status} retired={result.quarantined}")
                    if result.status == "pinned":
                        pinned_ever[target] = (target_fact.subject, target_fact.predicate, target_fact.object, "pinned")
        elif roll < 0.50:
            out = gate.remember([Triple("Acme", "employer", "Acme")], scope=rng.choice(SCOPES))[0]
            log.append(f"axiom-violator -> {out.status}")
        else:
            t, scope = random_triple(rng), rng.choice(SCOPES)
            out = gate.remember([t], scope=scope)[0]
            log.append(f"write {scope} {t.subject} {t.predicate} {t.object} -> {out.status}")
        check_invariant(store, pinned_ever, step, log)
