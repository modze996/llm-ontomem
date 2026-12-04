"""Behavior tests for the agent-facing tools: the MemoryTools methods and the registered MCP tool list."""

import pytest

from ontomem.gate import Triple
from ontomem.tools import MemoryTools, default_scope

EMPLOYER = {"subject": "Alice", "predicate": "employer", "object": "Acme"}


def tools_for(gate, default_scope="global"):
    return MemoryTools(gate, default_scope)


def test_get_schema_lists_classes_and_predicates_with_their_constraints(gate):
    schema = tools_for(gate).get_schema()

    assert {"Person", "Organization", "Project", "Tool"} <= set(schema["classes"])
    employer = next(p for p in schema["predicates"] if p["name"] == "employer")
    assert employer == {
        "name": "employer", "kind": "object", "domain": ["Person"], "range": ["Organization"], "functional": True,
    }
    uses = next(p for p in schema["predicates"] if p["name"] == "uses")
    assert uses["functional"] is False
    assert "open" in schema["note"]


def test_remember_returns_one_outcome_per_triple(gate):
    result = tools_for(gate).remember([EMPLOYER, {"subject": "Alice", "predicate": "likes", "object": "tea"}])

    assert [r["status"] for r in result] == ["verified", "open"]
    assert all(isinstance(r["fact_id"], int) for r in result)


def test_remember_explains_a_quarantined_triple(gate, store):
    [fact] = gate.remember([Triple("Alice", "employer", "Acme")])
    gate.pin(fact.fact_id)

    [result] = tools_for(gate).remember([{**EMPLOYER, "object": "Initech"}])

    assert result["status"] == "quarantined"
    assert result["kind"] == "conflicting_value"
    assert "Acme" in result["message"] and "Initech" in result["message"]
    assert result["conflicting_fact_id"] == fact.fact_id
    assert "fact_id" not in result  # nothing was stored


def test_remember_uses_the_default_scope_unless_one_is_given(gate, store):
    tools = tools_for(gate, default_scope="project:demo")

    tools.remember([EMPLOYER])
    tools.remember([{"subject": "Bob", "predicate": "employer", "object": "Acme"}], scope="global")

    assert {(f.subject, f.scope) for f in store.recall("project:demo")} == {("Alice", "project:demo"), ("Bob", "global")}


@pytest.mark.parametrize(
    "bad",
    [
        "not a list",
        [{"subject": "Alice", "predicate": "employer"}],
        [{**EMPLOYER, "subject": ""}],
        [{**EMPLOYER, "object": 3}],
        [{**EMPLOYER, "tier": "pinned"}],  # the agent has no way to claim a tier
        [EMPLOYER, "second one is not a dict"],
    ],
)
def test_remember_rejects_malformed_triples_without_storing_anything(gate, store, bad):
    with pytest.raises(ValueError):
        tools_for(gate).remember(bad)

    assert store.recall() == []


@pytest.mark.parametrize("scope", ["", "projects:x", "project:", "Global"])
def test_remember_rejects_an_invalid_scope(gate, scope):
    with pytest.raises(ValueError):
        tools_for(gate).remember([EMPLOYER], scope=scope)


def triples(facts):
    return [(f["subject"], f["predicate"], f["object"]) for f in facts]


def test_recall_returns_facts_about_the_entities_the_query_names(gate):
    gate.remember([Triple("Alice", "employer", "Acme"), Triple("Alice", "primaryLanguage", "Python"),
                   Triple("Bob", "employer", "Initech")])

    facts = tools_for(gate).recall("What does Alice do?")

    assert sorted(triples(facts)) == [("Alice", "employer", "Acme"), ("Alice", "primaryLanguage", "Python")]


def test_recall_follows_one_hop_to_connected_entities_and_no_further(gate):
    gate.remember([Triple("Alice", "employer", "Acme"), Triple("Carol", "employer", "Acme"),
                   Triple("Carol", "primaryLanguage", "Rust")])

    facts = triples(tools_for(gate).recall("Alice"))

    assert facts[0] == ("Alice", "employer", "Acme")  # the direct match comes first
    assert ("Carol", "employer", "Acme") in facts  # one hop, through Acme
    assert ("Carol", "primaryLanguage", "Rust") not in facts  # two hops away


def test_recall_matches_a_partial_name_of_a_known_entity(gate):
    gate.remember([Triple("Markus Modzelewski", "employer", "Acme")])

    assert triples(tools_for(gate).recall("Markus")) == [("Markus Modzelewski", "employer", "Acme")]


def test_recall_ranks_by_directness_then_trust_then_project_scope(gate):
    gate.remember([Triple("Alice", "likes", "tea")])  # open
    [employer] = gate.remember([Triple("Alice", "employer", "Acme")])
    gate.pin(employer.fact_id)  # pinned
    gate.remember([Triple("Alice", "primaryLanguage", "Python")])  # verified, global
    gate.remember([Triple("Alice", "primaryLanguage", "Rust")], scope="project:demo")  # verified, project

    facts = tools_for(gate, "project:demo").recall("Alice")

    assert [(f["predicate"], f["object"], f["tier"], f["scope"]) for f in facts] == [
        ("employer", "Acme", "pinned", "global"),
        ("primaryLanguage", "Rust", "verified", "project:demo"),  # a project fact never hides the global one
        ("primaryLanguage", "Python", "verified", "global"),
        ("likes", "tea", "open", "global"),
    ]


def test_recall_hides_superseded_facts_unless_history_is_requested(gate):
    gate.remember([Triple("Alice", "employer", "Acme")])
    gate.remember([Triple("Alice", "employer", "Initech")])
    tools = tools_for(gate)

    assert [f["object"] for f in tools.recall("Alice")] == ["Initech"]
    history = tools.recall("Alice", include_history=True)
    assert {(f["object"], f["current"]) for f in history} == {("Acme", False), ("Initech", True)}


def test_recall_with_an_empty_query_lists_what_is_known_and_respects_limit(gate):
    gate.remember([Triple("Alice", "employer", "Acme"), Triple("Bob", "employer", "Initech"),
                   Triple("Carol", "employer", "Acme")])

    assert len(tools_for(gate).recall("")) == 3
    assert len(tools_for(gate).recall("", limit=2)) == 2


def test_recall_returns_nothing_when_no_entity_matches(gate):
    gate.remember([Triple("Alice", "employer", "Acme")])

    assert tools_for(gate).recall("zebra") == []


@pytest.mark.parametrize("kwargs", [{"query": 3}, {"query": "x", "limit": 0}, {"query": "x", "limit": 101},
                                    {"query": "x", "scope": "nope"}])
def test_recall_rejects_invalid_arguments(gate, kwargs):
    with pytest.raises(ValueError):
        tools_for(gate).recall(**kwargs)


def test_default_scope_comes_from_the_environment_first(tmp_path):
    (tmp_path / ".git").mkdir()

    assert default_scope(tmp_path, {"ONTOMEM_SCOPE": "project:custom"}) == "project:custom"
    assert default_scope(tmp_path, {"ONTOMEM_SCOPE": "global"}) == "global"


def test_default_scope_is_the_project_named_after_the_git_root(tmp_path):
    root = tmp_path / "my-project"
    (root / ".git").mkdir(parents=True)
    nested = root / "src" / "deep"
    nested.mkdir(parents=True)

    assert default_scope(nested, {}) == "project:my-project"


def test_default_scope_is_global_outside_a_git_repository(tmp_path):
    assert default_scope(tmp_path, {}) == "global"


def test_default_scope_rejects_an_invalid_environment_value(tmp_path):
    with pytest.raises(ValueError):
        default_scope(tmp_path, {"ONTOMEM_SCOPE": "bogus"})
