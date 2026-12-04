"""Behavior tests at two seams: Gate.remember and Store.recall (plus Store.pin as setup)."""

import pytest

from ontomem.gate import Gate, Triple
from ontomem.ontology import build_core
from ontomem.store import Store


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "mem.db")


@pytest.fixture
def gate(store, tmp_path):
    return Gate(store, build_core(tmp_path / "core.owl"))


def current(store, scope="global"):
    return sorted((f.subject, f.predicate, f.object, f.tier) for f in store.recall(scope))


def test_new_fact_in_known_predicate_is_verified(gate, store):
    [out] = gate.remember([Triple("Markus", "employer", "BTC")])

    assert out.status == "verified"
    assert current(store) == [("Markus", "employer", "BTC", "verified")]


def test_conflicting_update_supersedes_unpinned_fact(gate, store):
    gate.remember([Triple("Markus", "employer", "BTC")])

    [out] = gate.remember([Triple("Markus", "employer", "Acme")])

    assert out.status == "superseded"
    assert current(store) == [("Markus", "employer", "Acme", "verified")]


def test_conflict_with_pinned_fact_is_quarantined_and_truth_stays(gate, store):
    [first] = gate.remember([Triple("Markus", "employer", "BTC")])
    gate.pin(first.fact_id)

    [out] = gate.remember([Triple("Markus", "employer", "Acme")])

    assert out.status == "quarantined"
    assert out.kind == "conflicting_value"
    assert out.conflicting_fact_id == first.fact_id
    assert "Markus" in out.message and "BTC" in out.message and "Acme" in out.message
    assert current(store) == [("Markus", "employer", "BTC", "pinned")]


def test_unknown_predicate_is_stored_as_open_never_verified(gate, store):
    [out] = gate.remember([Triple("Markus", "likes", "coffee")])

    assert out.status == "open"
    assert current(store) == [("Markus", "likes", "coffee", "open")]


def test_cardinality_conflict_is_caught_because_individuals_are_distinct(gate, store):
    # hasLead allows one lead per project but is not functional, so only the reasoner can object.
    # Without asserting Alice and Bob distinct it would just infer they are the same person.
    [lead] = gate.remember([Triple("Apollo", "hasLead", "Alice")])
    gate.pin(lead.fact_id)

    [out] = gate.remember([Triple("Apollo", "hasLead", "Bob")])

    assert out.status == "quarantined"
    assert out.kind == "inconsistent_ontology"
    assert out.explanation_level == "suspects"
    assert "Alice" in out.message
    assert current(store) == [("Apollo", "hasLead", "Alice", "pinned")]


def test_triple_that_violates_axioms_alone_is_quarantined_as_axiom_violation(gate, store):
    # An organization cannot be its own employer-person: Person and Organization are disjoint.
    [out] = gate.remember([Triple("Acme", "employer", "Acme")])

    assert out.status == "quarantined"
    assert out.explanation_level == "axiom_only"
    assert current(store) == []


def test_rewriting_an_identical_fact_does_not_duplicate_it(gate, store):
    [first] = gate.remember([Triple("Markus", "employer", "BTC")])

    [again] = gate.remember([Triple("Markus", "employer", "BTC")])

    assert again.status == "unchanged"
    assert again.fact_id == first.fact_id
    assert current(store) == [("Markus", "employer", "BTC", "verified")]


def test_same_functional_predicate_in_two_projects_does_not_conflict(gate, store):
    [a] = gate.remember([Triple("Markus", "primaryLanguage", "Python")], scope="project:a")
    [b] = gate.remember([Triple("Markus", "primaryLanguage", "TypeScript")], scope="project:b")

    assert (a.status, b.status) == ("verified", "verified")
    assert current(store, "project:a") == [("Markus", "primaryLanguage", "Python", "verified")]
    assert current(store, "project:b") == [("Markus", "primaryLanguage", "TypeScript", "verified")]


def test_project_write_against_global_pin_is_quarantined(gate, store):
    [pin] = gate.remember([Triple("Markus", "employer", "BTC")])
    gate.pin(pin.fact_id)

    [out] = gate.remember([Triple("Markus", "employer", "Acme")], scope="project:a")

    assert out.status == "quarantined"
    assert out.conflicting_fact_id == pin.fact_id
    assert current(store, "project:a") == [("Markus", "employer", "BTC", "pinned")]


def test_global_write_is_not_checked_against_project_facts(gate, store):
    gate.remember([Triple("Markus", "employer", "Acme")], scope="project:a")

    [out] = gate.remember([Triple("Markus", "employer", "BTC")])

    assert out.status == "verified"
    assert current(store, "project:a") == [
        ("Markus", "employer", "Acme", "verified"),
        ("Markus", "employer", "BTC", "verified"),
    ]


def test_alias_resolves_to_the_same_entity_so_a_pinned_fact_still_binds(gate, store):
    [pin] = gate.remember([Triple("Markus Modzelewski", "employer", "BTC")])
    gate.pin(pin.fact_id)
    store.add_alias("Markus Modzelewski", "mamo")

    [out] = gate.remember([Triple("mamo", "employer", "Acme")])

    assert out.status == "quarantined"
    assert out.kind == "conflicting_value"
    assert out.conflicting_fact_id == pin.fact_id
    assert current(store) == [("Markus Modzelewski", "employer", "BTC", "pinned")]


def test_partial_name_of_a_known_entity_is_quarantined_as_possible_duplicate(gate, store):
    gate.remember([Triple("Markus Modzelewski", "employer", "BTC")])

    [out] = gate.remember([Triple("Markus", "employer", "Acme")])

    assert out.status == "quarantined"
    assert out.kind == "possible_duplicate"
    assert "Markus Modzelewski" in out.message
    assert current(store) == [("Markus Modzelewski", "employer", "BTC", "verified")]


def test_pin_that_conflicts_with_an_existing_pin_is_rejected(gate, store):
    # A global pin binds in every project, so it must not contradict a pin made inside one.
    [in_project] = gate.remember([Triple("Markus", "employer", "Acme")], scope="project:a")
    gate.pin(in_project.fact_id)
    [global_fact] = gate.remember([Triple("Markus", "employer", "BTC")])

    result = gate.pin(global_fact.fact_id)

    assert result.status == "rejected"
    assert result.kind == "conflicting_value"
    assert result.conflicting_fact_id == in_project.fact_id
    assert current(store) == [("Markus", "employer", "BTC", "verified")]


def test_pin_of_a_fact_that_violates_the_axioms_is_rejected(gate, store):
    # Simulates a fact stored under an older ontology that the current axioms no longer allow.
    acme = store.add_entity("Acme")
    fact_id = store.add_fact(acme, "employer", str(acme), True, "verified", "global")

    result = gate.pin(fact_id)

    assert result.status == "rejected"
    assert result.explanation_level == "axiom_only"
    assert current(store) == [("Acme", "employer", "Acme", "verified")]


def test_pinning_a_consistent_fact_succeeds_and_is_idempotent(gate, store):
    [out] = gate.remember([Triple("Markus", "employer", "BTC")])

    assert gate.pin(out.fact_id).status == "pinned"
    assert gate.pin(out.fact_id).status == "pinned"
    assert current(store) == [("Markus", "employer", "BTC", "pinned")]


def test_history_keeps_the_superseded_fact_linked_to_its_replacement(gate, store):
    [old] = gate.remember([Triple("Markus", "employer", "BTC")])
    [new] = gate.remember([Triple("Markus", "employer", "Acme")])

    by_id = {f.id: f for f in store.recall(include_history=True)}

    assert by_id[old.fact_id].superseded_by == new.fact_id
    assert by_id[new.fact_id].superseded_by is None


def test_project_write_does_not_supersede_an_unpinned_global_fact(gate, store):
    gate.remember([Triple("Markus", "employer", "BTC")])

    [out] = gate.remember([Triple("Markus", "employer", "Acme")], scope="project:a")

    assert out.status == "verified"
    assert current(store) == [("Markus", "employer", "BTC", "verified")]
    assert current(store, "project:a") == [
        ("Markus", "employer", "Acme", "verified"),
        ("Markus", "employer", "BTC", "verified"),
    ]


def test_pin_retires_and_quarantines_unpinned_facts_it_contradicts(gate, store):
    [in_project] = gate.remember([Triple("Markus", "employer", "Acme")], scope="project:a")
    [global_fact] = gate.remember([Triple("Markus", "employer", "BTC")])

    result = gate.pin(global_fact.fact_id)

    assert result.status == "pinned"
    assert result.quarantined == [in_project.fact_id]
    assert current(store, "project:a") == [("Markus", "employer", "BTC", "pinned")]
    [item] = store.quarantine()
    assert item.conflicting_fact_id == global_fact.fact_id
    assert item.kind == "conflicting_value"
    assert item.scope == "project:a"
    assert "Acme" in item.message and "BTC" in item.message


def test_pin_leaves_unpinned_facts_it_does_not_contradict(gate, store):
    gate.remember([Triple("Markus", "employer", "BTC")], scope="project:a")
    [global_fact] = gate.remember([Triple("Markus", "employer", "BTC")])

    result = gate.pin(global_fact.fact_id)

    assert result.quarantined == []
    assert store.quarantine() == []
    assert current(store, "project:a") == [
        ("Markus", "employer", "BTC", "pinned"),
        ("Markus", "employer", "BTC", "verified"),
    ]
