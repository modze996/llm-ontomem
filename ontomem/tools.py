"""The agent-facing tools as plain functions over a Gate. Only agent-safe operations live here:
pinning, resolving quarantine and deleting stay with the user (CLI), never in this module."""

import re
from collections.abc import Mapping
from pathlib import Path

from ontomem.gate import Gate, Outcome, Triple
from ontomem.store import Fact

SCHEMA_NOTE = (
    "Prefer these predicates. A predicate not listed is still accepted and stored with tier 'open', "
    "meaning the ontology could not check it."
)


class MemoryTools:
    def __init__(self, gate: Gate, default_scope: str = "global"):
        self.gate = gate
        self.default_scope = default_scope

    def get_schema(self) -> dict:
        return {**self.gate.schema(), "note": SCHEMA_NOTE}

    def remember(self, triples: list[dict], scope: str | None = None) -> list[dict]:
        parsed = [_parse_triple(t) for t in _as_list(triples)]  # validate everything before storing anything
        scope = self.default_scope if scope is None else _check_scope(scope)
        return [_outcome_dict(o) for o in self.gate.remember(parsed, scope=scope)]

    def recall(self, query: str, scope: str | None = None, include_history: bool = False, limit: int = 20) -> list[dict]:
        """Facts about the entities the query names plus one hop out, best first: direct matches, then trust
        (pinned, verified, open), then project facts before global ones. An empty query lists everything known."""
        if not isinstance(query, str):
            raise ValueError("query must be a string")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_LIMIT:
            raise ValueError(f"limit must be an integer from 1 to {MAX_LIMIT}")
        scope = self.default_scope if scope is None else _check_scope(scope)

        facts = self.gate.store.recall(scope, include_history)
        words = set(re.findall(r"\w+", query.lower()))
        if not words:
            direct, expanded = facts, []
        else:
            labels = self.gate.store.entity_labels()
            matched = {i for i, names in labels.items() if any(_names_overlap(words, n) for n in names)}
            direct = [f for f in facts if f.subject_id in matched or f.object_id in matched]
            direct_ids = {f.id for f in direct}
            neighbours = {e for f in direct for e in (f.subject_id, f.object_id) if e is not None} - matched
            expanded = [
                f for f in facts if f.id not in direct_ids and (f.subject_id in neighbours or f.object_id in neighbours)
            ]
        ranked = sorted(
            [(0, f) for f in direct] + [(1, f) for f in expanded],
            key=lambda pair: (pair[0], TIER_RANK[pair[1].tier], pair[1].scope == "global", pair[1].id),
        )
        return [_fact_dict(f) for _, f in ranked[:limit]]


MAX_LIMIT = 100
TIER_RANK = {"pinned": 0, "verified": 1, "open": 2}


def _names_overlap(words: set[str], name: str) -> bool:
    """The query mentions the whole name, or the query is a part of the name ("Markus" for "Markus Modzelewski")."""
    name_words = set(re.findall(r"\w+", name.lower()))
    return bool(name_words) and (name_words <= words or words <= name_words)


def _fact_dict(f: Fact) -> dict:
    fact = {
        "id": f.id, "subject": f.subject, "predicate": f.predicate, "object": f.object, "tier": f.tier,
        "scope": f.scope, "current": f.valid_to is None,
    }
    if f.superseded_by is not None:
        fact["superseded_by"] = f.superseded_by
    return fact


_TRIPLE_KEYS = {"subject", "predicate", "object", "evidence"}
_SCOPE = re.compile(r"^(global|project:\S+)$")


def _as_list(triples) -> list:
    if not isinstance(triples, list):
        raise ValueError("triples must be a list of {subject, predicate, object} objects")
    return triples


def _parse_triple(raw) -> Triple:
    if not isinstance(raw, dict):
        raise ValueError(f"each triple must be an object, got {type(raw).__name__}")
    if unknown := set(raw) - _TRIPLE_KEYS:
        raise ValueError(f"unknown triple keys {sorted(unknown)}; allowed: {sorted(_TRIPLE_KEYS)}")
    for key in ("subject", "predicate", "object"):
        if not isinstance(raw.get(key), str) or not raw[key].strip():
            raise ValueError(f"triple.{key} must be a non-empty string")
    evidence = raw.get("evidence")
    if evidence is not None and not isinstance(evidence, str):
        raise ValueError("triple.evidence must be a string")
    return Triple(raw["subject"], raw["predicate"], raw["object"], evidence)


def _check_scope(scope: str) -> str:
    if not isinstance(scope, str) or not _SCOPE.match(scope):
        raise ValueError("scope must be 'global' or 'project:<name>'")
    return scope


def _outcome_dict(outcome: Outcome) -> dict:
    fields = {
        "status": outcome.status, "fact_id": outcome.fact_id, "message": outcome.message or None,
        "kind": outcome.kind, "explanation_level": outcome.explanation_level,
        "conflicting_fact_id": outcome.conflicting_fact_id,
    }
    return {k: v for k, v in fields.items() if v is not None}


def default_scope(cwd: Path, env: Mapping[str, str]) -> str:
    """Scope for writes that name none: ONTOMEM_SCOPE, else the project named after the git root, else global."""
    if env.get("ONTOMEM_SCOPE"):
        return _check_scope(env["ONTOMEM_SCOPE"])
    for folder in (cwd, *cwd.parents):
        if (folder / ".git").exists():
            return f"project:{folder.name}"
    return "global"
