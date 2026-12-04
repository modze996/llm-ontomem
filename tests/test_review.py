"""Behavior tests for resolving quarantine at two seams: Gate.resolve and run_review."""

from ontomem.gate import Triple
from ontomem.review import run_review


def current(store, scope="global"):
    return sorted((f.subject, f.predicate, f.object, f.tier) for f in store.recall(scope))


def quarantine_one(gate, store):
    """A pinned employer BTC for Markus, then a conflicting write that lands in quarantine."""
    [pin] = gate.remember([Triple("Markus", "employer", "BTC")])
    gate.pin(pin.fact_id)
    [out] = gate.remember([Triple("Markus", "employer", "Acme")])
    assert out.status == "quarantined"
    return pin.fact_id, out.quarantine_id


def test_discard_closes_the_item_and_keeps_the_truth(gate, store):
    pin_id, qid = quarantine_one(gate, store)

    result = gate.resolve(qid, "discard")

    assert result.status == "discarded"
    assert store.quarantine() == []
    assert [item.id for item in store.quarantine("discarded")] == [qid]
    assert current(store) == [("Markus", "employer", "BTC", "pinned")]


def test_replace_makes_the_quarantined_value_the_new_pinned_truth(gate, store):
    pin_id, qid = quarantine_one(gate, store)

    result = gate.resolve(qid, "replace")

    assert result.status == "replaced"
    assert current(store) == [("Markus", "employer", "Acme", "pinned")]
    history = {f.id: f for f in store.recall(include_history=True)}
    assert history[pin_id].superseded_by == result.fact_id
    assert store.quarantine() == []
    assert [(a.action, a.ref_id) for a in store.audit_log()] == [("replace", result.fact_id)]


import pytest  # noqa: E402


def quarantine_duplicate(gate, store):
    gate.remember([Triple("Markus Modzelewski", "employer", "BTC")])
    [out] = gate.remember([Triple("Markus", "employer", "Acme")])
    assert out.kind == "possible_duplicate"
    return out.quarantine_id


def test_replace_is_refused_for_items_that_do_not_conflict_with_a_pin(gate, store):
    qid = quarantine_duplicate(gate, store)

    with pytest.raises(ValueError):
        gate.resolve(qid, "replace")

    assert [item.id for item in store.quarantine()] == [qid]


def test_replace_is_rejected_when_the_value_still_contradicts_another_pin(gate, store):
    pin_id, qid = quarantine_one(gate, store)
    # Simulates drift: a pin in a project that the global replace would now contradict.
    markus = store.find_entity("Markus")
    other = store.add_fact(markus, "employer", str(store.add_entity("Initech")), True, "pinned", "project:a")

    result = gate.resolve(qid, "replace")

    assert result.status == "rejected"
    assert result.conflicting_fact_id == other
    assert [item.id for item in store.quarantine()] == [qid]
    assert current(store) == [("Markus", "employer", "BTC", "pinned")]


def test_merge_adds_an_alias_and_reruns_the_write(gate, store):
    qid = quarantine_duplicate(gate, store)

    result = gate.resolve(qid, "merge", candidate="Markus Modzelewski")

    assert result.status == "superseded"
    assert current(store) == [("Markus Modzelewski", "employer", "Acme", "verified")]
    assert store.quarantine() == []
    # the alias now resolves, so a later write about "Markus" lands on the same entity
    assert gate.remember([Triple("Markus", "primaryLanguage", "Python")])[0].status == "verified"
    assert {f.subject for f in store.recall()} == {"Markus Modzelewski"}


def test_merge_only_accepts_a_listed_candidate(gate, store):
    qid = quarantine_duplicate(gate, store)

    with pytest.raises(ValueError):
        gate.resolve(qid, "merge", candidate="Somebody Else")

    assert [item.id for item in store.quarantine()] == [qid]


def test_new_entity_keeps_the_name_separate(gate, store):
    qid = quarantine_duplicate(gate, store)

    result = gate.resolve(qid, "new")

    assert result.status == "verified"
    assert current(store) == [
        ("Markus", "employer", "Acme", "verified"),
        ("Markus Modzelewski", "employer", "BTC", "verified"),
    ]
    assert store.quarantine() == []
    assert gate.remember([Triple("Markus", "employer", "Acme")])[0].status == "unchanged"


def scripted(answers):
    """ask/say pair: ask returns the next scripted answer, say collects everything shown."""
    remaining, shown = iter(answers), []
    return (lambda prompt: next(remaining)), shown.append, shown


def test_review_discards_an_item_and_shows_what_it_is_about(gate, store):
    quarantine_one(gate, store)
    ask, say, shown = scripted(["d"])

    summary = run_review(gate, ask, say)

    assert summary["discarded"] == 1
    assert store.quarantine() == []
    text = "\n".join(shown)
    assert "Markus employer Acme" in text and "pinned" in text and "Markus employer BTC" in text


def test_review_replace_needs_an_explicit_yes(gate, store):
    quarantine_one(gate, store)
    ask, say, shown = scripted(["r", "no", "r", "yes"])

    summary = run_review(gate, ask, say)

    assert summary["replaced"] == 1
    assert current(store) == [("Markus", "employer", "Acme", "pinned")]
    assert any("global" in line and "BTC" in line for line in shown)  # the confirmation names scope and old pin


def test_review_declined_replace_changes_nothing(gate, store):
    quarantine_one(gate, store)
    ask, say, _ = scripted(["r", "no", "s"])

    summary = run_review(gate, ask, say)

    assert summary["skipped"] == 1 and summary["replaced"] == 0
    assert current(store) == [("Markus", "employer", "BTC", "pinned")]
    assert len(store.quarantine()) == 1


def test_review_only_offers_actions_that_apply(gate, store):
    quarantine_duplicate(gate, store)
    ask, say, shown = scripted(["r", "m"])  # replace is not offered for a duplicate; merge is

    summary = run_review(gate, ask, say)

    assert summary["merged"] == 1
    assert any("not available" in line.lower() or "unknown" in line.lower() for line in shown)
    assert current(store) == [("Markus Modzelewski", "employer", "Acme", "verified")]


def test_review_quit_leaves_the_remaining_items_pending(gate, store):
    quarantine_one(gate, store)
    gate.remember([Triple("Markus", "employer", "Initech")])
    ask, say, _ = scripted(["q"])

    run_review(gate, ask, say)

    assert len(store.quarantine()) == 2


def test_review_can_be_limited_to_one_scope(gate, store):
    quarantine_one(gate, store)
    gate.remember([Triple("Markus", "employer", "Initech")], scope="project:a")
    ask, say, _ = scripted(["d"])

    summary = run_review(gate, ask, say, scope="project:a")

    assert summary["discarded"] == 1
    assert [item.scope for item in store.quarantine()] == ["global"]
