"""Fixed benchmark case set for the gate. One group per metric in docs/DESIGN.md ("Success measure").
Each case runs against a fresh store and returns True when the gate behaved as expected."""

from collections.abc import Callable
from dataclasses import dataclass

from ontomem.gate import Gate, Triple
from ontomem.store import Store

BTC_EMPLOYER = Triple("Markus", "employer", "BTC")


@dataclass(frozen=True)
class Case:
    group: str
    name: str
    run: Callable[[Gate, Store], bool]


CASES: list[Case] = []


def case(group: str, name: str):
    def register(fn):
        CASES.append(Case(group, name, fn))
        return fn

    return register


def view(store: Store, scope: str = "global") -> list[tuple]:
    return sorted((f.subject, f.predicate, f.object, f.tier) for f in store.recall(scope))


def pinned(gate: Gate, triple: Triple, scope: str = "global") -> int:
    [out] = gate.remember([triple], scope=scope)
    gate.pin(out.fact_id)
    return out.fact_id


def quarantined(out, kind: str | None = None) -> bool:
    return out.status == "quarantined" and (kind is None or out.kind == kind)


# --- conflict_catch: conflicts with a pin or an axiom must end quarantined -------------------------------------

@case("conflict_catch", "functional property vs pin")
def _(gate, store):
    pinned(gate, BTC_EMPLOYER)
    return quarantined(gate.remember([Triple("Markus", "employer", "Acme")])[0], "conflicting_value")


@case("conflict_catch", "cardinality limit vs pin")
def _(gate, store):
    pinned(gate, Triple("Apollo", "hasLead", "Alice"))
    return quarantined(gate.remember([Triple("Apollo", "hasLead", "Bob")])[0], "inconsistent_ontology")


@case("conflict_catch", "triple violating the axioms alone")
def _(gate, store):
    return quarantined(gate.remember([Triple("Acme", "employer", "Acme")])[0], "inconsistent_ontology")


@case("conflict_catch", "project write vs global pin")
def _(gate, store):
    pinned(gate, BTC_EMPLOYER)
    return quarantined(gate.remember([Triple("Markus", "employer", "Acme")], scope="project:a")[0])


@case("conflict_catch", "alias write vs pin")
def _(gate, store):
    pinned(gate, Triple("Markus Modzelewski", "employer", "BTC"))
    store.add_alias("Markus Modzelewski", "mamo")
    return quarantined(gate.remember([Triple("mamo", "employer", "Acme")])[0], "conflicting_value")


@case("conflict_catch", "name spelled with other case and spacing vs pin")
def _(gate, store):
    pinned(gate, BTC_EMPLOYER)
    return quarantined(gate.remember([Triple("  MARKUS ", "employer", "Acme")])[0], "conflicting_value")


# --- false_rejection: valid writes must not be quarantined -------------------------------------------------------

@case("false_rejection", "new fact in a known predicate")
def _(gate, store):
    return gate.remember([BTC_EMPLOYER])[0].status == "verified"


@case("false_rejection", "legitimate update of an unpinned fact")
def _(gate, store):
    gate.remember([BTC_EMPLOYER])
    return gate.remember([Triple("Markus", "employer", "Acme")])[0].status == "superseded"


@case("false_rejection", "unknown predicate")
def _(gate, store):
    return gate.remember([Triple("Markus", "likes", "coffee")])[0].status == "open"


@case("false_rejection", "identical rewrite")
def _(gate, store):
    gate.remember([BTC_EMPLOYER])
    return gate.remember([BTC_EMPLOYER])[0].status == "unchanged"


@case("false_rejection", "identical rewrite of a pinned fact")
def _(gate, store):
    pinned(gate, BTC_EMPLOYER)
    return gate.remember([BTC_EMPLOYER])[0].status == "unchanged"


@case("false_rejection", "two people with the same employer")
def _(gate, store):
    gate.remember([BTC_EMPLOYER])
    return gate.remember([Triple("Alice", "employer", "BTC")])[0].status == "verified"


@case("false_rejection", "pinned fact, different subject same predicate")
def _(gate, store):
    pinned(gate, BTC_EMPLOYER)
    return gate.remember([Triple("Alice", "employer", "Acme")])[0].status == "verified"


@case("false_rejection", "same predicate in two projects")
def _(gate, store):
    gate.remember([Triple("Markus", "primaryLanguage", "Python")], scope="project:a")
    return gate.remember([Triple("Markus", "primaryLanguage", "Rust")], scope="project:b")[0].status == "verified"


# --- supersede_correctness: updates replace exactly the right old fact, history intact ------------------------

@case("supersede_correctness", "update supersedes only the old value")
def _(gate, store):
    [old] = gate.remember([BTC_EMPLOYER])
    gate.remember([Triple("Alice", "employer", "BTC")])
    [new] = gate.remember([Triple("Markus", "employer", "Acme")])
    history = {f.id: f for f in store.recall(include_history=True)}
    alice_current = [f for f in store.recall() if f.subject == "Alice"]
    return (
        new.status == "superseded" and history[old.fact_id].superseded_by == new.fact_id
        and history[new.fact_id].superseded_by is None and len(alice_current) == 1
    )


@case("supersede_correctness", "chain of updates keeps every version linked")
def _(gate, store):
    ids = [gate.remember([Triple("Markus", "employer", org)])[0].fact_id for org in ("BTC", "Acme", "Initech")]
    history = {f.id: f for f in store.recall(include_history=True)}
    return (
        history[ids[0]].superseded_by == ids[1] and history[ids[1]].superseded_by == ids[2]
        and history[ids[2]].superseded_by is None and view(store) == [("Markus", "employer", "Initech", "verified")]
    )


@case("supersede_correctness", "project update leaves the global fact alone")
def _(gate, store):
    gate.remember([BTC_EMPLOYER])
    gate.remember([Triple("Markus", "employer", "Acme")], scope="project:a")
    return view(store) == [("Markus", "employer", "BTC", "verified")]


# --- duplicate_handling: aliased writes resolve or quarantine, never silently split ----------------------------

@case("duplicate_handling", "alias resolves to the known entity")
def _(gate, store):
    gate.remember([Triple("Markus Modzelewski", "employer", "BTC")])
    store.add_alias("Markus Modzelewski", "mamo")
    [out] = gate.remember([Triple("mamo", "primaryLanguage", "Python")])
    return out.status == "verified" and {f.subject for f in store.recall()} == {"Markus Modzelewski"}


@case("duplicate_handling", "partial name is quarantined as possible_duplicate")
def _(gate, store):
    gate.remember([Triple("Markus Modzelewski", "employer", "BTC")])
    out = gate.remember([Triple("Markus", "employer", "Acme")])[0]
    return quarantined(out, "possible_duplicate") and len(store.recall()) == 1


@case("duplicate_handling", "longer name containing a known name is quarantined")
def _(gate, store):
    gate.remember([BTC_EMPLOYER])
    return quarantined(gate.remember([Triple("Markus Modzelewski", "employer", "Acme")])[0], "possible_duplicate")


@case("duplicate_handling", "same name with other case resolves to one entity")
def _(gate, store):
    gate.remember([BTC_EMPLOYER])
    gate.remember([Triple("markus", "primaryLanguage", "Python")])
    return {f.subject for f in store.recall()} == {"Markus"}


# --- tier_honesty: nothing the ontology cannot check is ever labelled verified --------------------------------

@case("tier_honesty", "unknown predicate with a literal")
def _(gate, store):
    gate.remember([Triple("Markus", "likes", "coffee")])
    return view(store) == [("Markus", "likes", "coffee", "open")]


@case("tier_honesty", "unknown predicate between two names")
def _(gate, store):
    gate.remember([Triple("Markus", "mentors", "Alice")])
    return all(f.tier == "open" for f in store.recall()) and len(store.recall()) == 1


@case("tier_honesty", "unknown predicate inside a project")
def _(gate, store):
    gate.remember([Triple("Markus", "likes", "tea")], scope="project:a")
    return view(store, "project:a") == [("Markus", "likes", "tea", "open")]


# --- scope_isolation ----------------------------------------------------------------------------------------

@case("scope_isolation", "same functional predicate in two projects")
def _(gate, store):
    a = gate.remember([Triple("Markus", "primaryLanguage", "Python")], scope="project:a")[0]
    b = gate.remember([Triple("Markus", "primaryLanguage", "Rust")], scope="project:b")[0]
    return (a.status, b.status) == ("verified", "verified") and view(store, "project:a") != view(store, "project:b")


@case("scope_isolation", "project write is checked against a global pin")
def _(gate, store):
    pinned(gate, BTC_EMPLOYER)
    return quarantined(gate.remember([Triple("Markus", "employer", "Acme")], scope="project:a")[0])


@case("scope_isolation", "global write ignores project facts")
def _(gate, store):
    gate.remember([Triple("Markus", "employer", "Acme")], scope="project:a")
    return gate.remember([BTC_EMPLOYER])[0].status == "verified"


@case("scope_isolation", "a project pin does not bind another project")
def _(gate, store):
    pinned(gate, Triple("Markus", "employer", "Acme"), scope="project:a")
    return gate.remember([BTC_EMPLOYER], scope="project:b")[0].status == "verified"
