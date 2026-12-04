"""Write gate: resolve entities, validate triples through llm-ontocheck, store or quarantine."""

import json
import re
from dataclasses import asdict, dataclass, field

from owlready2 import AllDifferent, DataProperty, FunctionalProperty, ObjectProperty, Thing

from ontomem.config import ensure_ontocheck_on_path
from ontomem.store import Store, normalize

ensure_ontocheck_on_path()
from core.reasoner import OntologyReasoner  # noqa: E402
from core.schema import DomainSchema  # noqa: E402
from core.validator import validate_triples  # noqa: E402

# Entities are looked up by IRI ("ent_<id>"), never by name, so ontocheck's fuzzy matching stays out of play.
SCHEMA = DomainSchema(identifying_properties=(), fuzzy_match_properties=(), predicates={})


@dataclass
class Triple:
    subject: str
    predicate: str
    object: str
    evidence: str | None = None


@dataclass
class _OntocheckTriple:
    """What ontocheck's validator reads: subject, predicate, obj."""

    subject: str
    predicate: str
    obj: str


@dataclass
class PinResult:
    status: str  # pinned | rejected
    message: str = ""
    kind: str | None = None
    explanation_level: str | None = None
    conflicting_fact_id: int | None = None
    quarantined: list[int] = field(default_factory=list)  # unpinned facts this pin retired into quarantine


@dataclass
class Outcome:
    status: str  # verified | open | superseded | unchanged | quarantined
    fact_id: int | None = None
    message: str = ""
    kind: str | None = None  # quarantine reason kind
    explanation_level: str | None = None  # exact | axiom_only | suspects
    conflicting_fact_id: int | None = None
    quarantine_id: int | None = None


class Gate:
    def __init__(self, store: Store, ontology_path: str):
        self.store = store
        self.ontology_path = ontology_path
        self._object_properties = {p.name for p in OntologyReasoner(ontology_path, SCHEMA).onto.object_properties()}

    def pin(self, fact_id: int) -> PinResult:
        """Pin a fact if it is consistent with the axioms and the pins it would bind alongside."""
        fact = self.store.get_fact(fact_id)
        if fact is None:
            raise ValueError(f"Unknown fact: {fact_id}")
        if fact.tier == "pinned":
            return PinResult("pinned")
        t = Triple(fact.subject, fact.predicate, fact.object)
        # A global pin binds in every project; a project pin binds in its project plus global.
        others = [f for f in self.store.pinned(None if fact.scope == "global" else fact.scope) if f.id != fact.id]
        violations = self._check(t, fact.scope, facts=others)
        if not violations or violations[0].kind == "unknown_predicate":
            self.store.mark_pinned(fact_id)
            return PinResult("pinned", quarantined=self._enforce_pin(fact))

        message, kind, level, conflicting_id = self._explain_rejection(t, fact.scope, violations[0], others)
        return PinResult("rejected", message, kind, level, conflicting_id)

    def _explain_rejection(self, t: Triple, scope: str, violation, pins: list) -> tuple:
        """(message, kind, explanation_level, conflicting_fact_id) for a triple rejected against `pins`."""
        if violation.kind == "conflicting_value":
            subject_id = self.store.find_entity(t.subject)
            conflicting = next((f for f in pins if f.subject_id == subject_id and f.predicate == t.predicate), None)
            return self._readable(violation.message, t), violation.kind, "exact", conflicting.id if conflicting else None
        if violation.kind == "inconsistent_ontology":
            if self._check(t, scope, facts=[]):
                return "violates ontology axioms", violation.kind, "axiom_only", None
            return "conflicts with existing pins", violation.kind, "suspects", None
        return self._readable(violation.message, t), violation.kind, "exact", None

    def resolve(self, quarantine_id: int, action: str, candidate: str | None = None) -> Outcome:
        """Resolve a pending quarantine item: discard, replace, merge (with `candidate`) or new."""
        item = self.store.get_quarantine(quarantine_id)
        if item is None:
            raise ValueError(f"No pending quarantine item {quarantine_id}")
        if action == "discard":
            self.store.set_quarantine_status(quarantine_id, "discarded")
            return Outcome("discarded")
        if action == "replace":
            return self._replace(item)
        if action in ("merge", "new"):
            t = self.triple_of(item)
            ambiguous = self._ambiguous_name(t)
            if item.kind != "possible_duplicate" or ambiguous is None:
                raise ValueError(f"{action} needs a pending possible_duplicate")
            name, similar = ambiguous
            if action == "merge":
                if candidate not in similar:
                    raise ValueError(f"merge candidate must be one of {similar}")
                self.store.add_alias(candidate, name)
                outcome = self._write(t, item.scope)
            else:
                outcome = self._write(t, item.scope, accepted_new=frozenset({normalize(name)}))
            self.store.set_quarantine_status(quarantine_id, "resolved")
            return outcome
        raise ValueError(f"Unknown action: {action}")

    def duplicate_candidates(self, item) -> tuple[str, list[str]] | None:
        """For a possible_duplicate item: (ambiguous name, known entities it may be), or None if not applicable."""
        return self._ambiguous_name(self.triple_of(item)) if item.kind == "possible_duplicate" else None

    @staticmethod
    def triple_of(item) -> Triple:
        data = json.loads(item.triple_json)
        return Triple(data["subject"], data["predicate"], data["object"], data.get("evidence"))

    def _replace(self, item) -> Outcome:
        """The user declares the quarantined value the truth: it replaces the conflicting pin, in that pin's scope."""
        old = self.store.get_fact(item.conflicting_fact_id) if item.conflicting_fact_id else None
        if item.kind != "conflicting_value" or old is None or old.tier != "pinned":
            raise ValueError("replace needs a conflict with a current pinned fact")
        t = self.triple_of(item)
        others = [f for f in self.store.pinned(None if old.scope == "global" else old.scope) if f.id != old.id]
        violations = self._check(t, old.scope, facts=others)
        if violations and violations[0].kind != "unknown_predicate":
            message, kind, level, conflicting_id = self._explain_rejection(t, old.scope, violations[0], others)
            return Outcome("rejected", message=message, kind=kind, explanation_level=level,
                           conflicting_fact_id=conflicting_id)
        new_id = self._store(t, old.scope, "pinned")
        self.store.supersede(old.id, new_id)
        self.store.log_action("replace", new_id, old.scope)
        self._enforce_pin(self.store.get_fact(new_id))
        self.store.set_quarantine_status(item.id, "resolved")
        return Outcome("replaced", new_id)

    def _enforce_pin(self, pin) -> list[int]:
        """Retire unpinned facts the new pin contradicts, each with a quarantine entry, so no current fact
        contradicts a pin. A global pin binds every scope; a project pin binds its own project only.

        ponytail: only candidates sharing the pin's subject are re-checked; cross-subject conflicts
        (inverse-functional, disjointness through another entity) wait for a full revalidate.
        """
        retired = []
        for scope in ([None] if pin.scope == "global" else [pin.scope]):
            for f in self.store.recall_current(scope):
                if f.tier == "pinned" or f.subject_id != pin.subject_id:
                    continue
                t = Triple(f.subject, f.predicate, f.object)
                violations = self._check(t, f.scope, facts=self.store.pinned(f.scope))
                if not violations or violations[0].kind == "unknown_predicate":
                    continue
                message = (
                    self._readable(violations[0].message, t) if violations[0].kind == "conflicting_value"
                    else "contradicts pinned facts"
                )
                self.store.add_quarantine(
                    json.dumps(asdict(t)), f.scope, violations[0].kind, f"{message} (pin #{pin.id})",
                    "exact", pin.id,
                )
                self.store.retire(f.id)
                retired.append(f.id)
        return retired

    def schema(self) -> dict:
        """Classes and predicates of the core ontology, for callers that want to prefer known predicates."""
        onto = OntologyReasoner(self.ontology_path, SCHEMA).onto

        def describe(prop, kind: str) -> dict:
            return {
                "name": prop.name, "kind": kind,
                "domain": sorted(c.name for c in prop.domain),
                "range": sorted(getattr(c, "name", getattr(c, "__name__", str(c))) for c in prop.range),
                "functional": issubclass(prop, FunctionalProperty),
            }

        predicates = [describe(p, "object") for p in onto.object_properties()]
        predicates += [describe(p, "data") for p in onto.data_properties()]
        return {"classes": sorted(c.name for c in onto.classes()), "predicates": sorted(predicates, key=lambda p: p["name"])}

    def remember(self, triples: list[Triple], scope: str = "global") -> list[Outcome]:
        return [self._write(t, scope) for t in triples]

    def _ambiguous_name(self, t: Triple, accepted_new: frozenset = frozenset()) -> tuple[str, list[str]] | None:
        """The first entity name in `t` with no exact match but similar known names, as (name, candidates)."""
        for name in (t.subject, t.object) if t.predicate in self._object_properties else (t.subject,):
            if normalize(name) in accepted_new or self.store.find_entity(name):
                continue
            if similar := self.store.similar_entities(name):
                return name, similar
        return None

    def _write(self, t: Triple, scope: str, accepted_new: frozenset = frozenset()) -> Outcome:
        if ambiguous := self._ambiguous_name(t, accepted_new):
            name, similar = ambiguous
            message = f"'{name}' may be the same entity as {', '.join(repr(s) for s in similar)}"
            return self._quarantine(t, scope, "possible_duplicate", message, "exact")
        same = self._identical_fact(t, scope)
        if same is not None:
            return Outcome("unchanged", same.id)
        violations = self._check(t, scope)
        if not violations:
            return Outcome("verified", self._store(t, scope, "verified"))

        violation = violations[0]
        if violation.kind == "unknown_predicate":
            # The ontology has no opinion: keep the fact, but never as verified.
            return Outcome("open", self._store(t, scope, "open"))
        old = None
        if violation.kind == "conflicting_value":
            old = self._conflicting_fact(t, scope)
            if old is not None and old.tier != "pinned":
                # Not truth: retry without the old fact; if the new value is otherwise consistent it replaces it.
                if not self._check(t, scope, skip={old.id}):
                    new_id = self._store(t, scope, "verified")
                    self.store.supersede(old.id, new_id)
                    return Outcome("superseded", new_id)
        if violation.kind == "inconsistent_ontology":
            # HermiT gives no message. One extra run against the axioms alone tells the two causes apart.
            visible = {f.id for f in self._validation_facts(scope)}
            if self._check(t, scope, skip=visible):
                return self._quarantine(t, scope, violation.kind, "violates ontology axioms", "axiom_only")
            pinned = [self._describe(f) for f in self._pinned_about(t, scope)]
            message = "conflicts with existing facts" + (f" (pinned: {'; '.join(pinned)})" if pinned else "")
            return self._quarantine(t, scope, violation.kind, message, "suspects")
        return self._quarantine(
            t, scope, violation.kind, self._readable(violation.message, t), "exact", old.id if old else None
        )

    def _quarantine(
        self, t: Triple, scope: str, kind: str, message: str, level: str, conflicting_id: int | None = None
    ) -> Outcome:
        quarantine_id = self.store.add_quarantine(json.dumps(asdict(t)), scope, kind, message, level, conflicting_id)
        return Outcome(
            "quarantined", message=message, kind=kind, explanation_level=level,
            conflicting_fact_id=conflicting_id, quarantine_id=quarantine_id,
        )

    def _pinned_about(self, t: Triple, scope: str):
        subject_id = self.store.find_entity(t.subject)
        return [f for f in self._validation_facts(scope) if f.tier == "pinned" and f.subject_id == subject_id]

    @staticmethod
    def _describe(f) -> str:
        return f"{f.subject} {f.predicate} {f.object}"

    def _readable(self, message: str, t: Triple) -> str:
        """Swap ontology identifiers ("core.ent_3") in ontocheck's message for entity names."""
        names = {str(i): n for i, n in self.store.entities()} | {"new_subject": t.subject, "new_object": t.object}
        return re.sub(r"(?:\w+\.)?ent_(new_subject|new_object|\d+)", lambda m: names[m.group(1)], message)

    def _identical_fact(self, t: Triple, scope: str):
        subject_id = self.store.find_entity(t.subject)
        object_id = self.store.find_entity(t.object)
        return next(
            (
                f for f in self._validation_facts(scope)
                if f.subject_id == subject_id and f.predicate == t.predicate
                and (f.object_id == object_id if f.object_id else f.object == t.object)
            ),
            None,
        )

    def _validation_facts(self, scope: str) -> list:
        """What a write in `scope` is checked against: global facts for a global write, otherwise global pins
        plus that project's own facts. An unpinned global fact is a default a project may override."""
        if scope == "global":
            return self.store.recall("global")
        return [f for f in self.store.recall(scope) if f.scope == scope or f.tier == "pinned"]

    def _conflicting_fact(self, t: Triple, scope: str):
        # ponytail: functional-property conflicts only (same subject + predicate); inverse-functional later
        subject_id = self.store.find_entity(t.subject)
        return next(
            (f for f in self._validation_facts(scope) if f.subject_id == subject_id and f.predicate == t.predicate), None
        )

    def _check(self, t: Triple, scope: str, skip: frozenset | set = frozenset(), facts: list | None = None) -> list:
        """Validate one triple against axioms plus visible facts (minus `skip`, or exactly `facts`) via ontocheck."""
        reasoner = self._snapshot(scope, skip, facts)
        subject_id = self.store.find_entity(t.subject)
        subj_ident = f"ent_{subject_id}" if subject_id else "ent_new_subject"
        if subject_id is None:
            with reasoner.onto:
                Thing(subj_ident).label = [t.subject]
        obj_ident = t.object
        if t.predicate in self._object_properties:
            object_id = self.store.find_entity(t.object)
            obj_ident = f"ent_{object_id}" if object_id else "ent_new_object"
            if object_id is None and normalize(t.object) == normalize(t.subject) and subject_id is None:
                obj_ident = subj_ident  # same new name on both sides is one entity, not two
            elif object_id is None:
                with reasoner.onto:
                    Thing(obj_ident).label = [t.object]
        with reasoner.onto:
            # OWL has no unique-name assumption: without this, a second value for a cardinality-limited
            # property just infers "same individual". Must include the candidate's new individuals.
            individuals = list(reasoner.onto.individuals())
            if len(individuals) > 1:
                AllDifferent(individuals)
        return validate_triples(reasoner, [_OntocheckTriple(subj_ident, t.predicate, obj_ident)])

    def _store(self, t: Triple, scope: str, tier: str) -> int:
        is_object = t.predicate in self._object_properties
        subject_id = self.store.find_entity(t.subject) or self.store.add_entity(t.subject)
        if is_object:
            object_id = self.store.find_entity(t.object) or self.store.add_entity(t.object)
        return self.store.add_fact(
            subject_id, t.predicate, str(object_id) if is_object else t.object, is_object, tier, scope, t.evidence
        )

    def _snapshot(self, scope: str, skip: frozenset | set = frozenset(), facts: list | None = None) -> OntologyReasoner:
        """Fresh reasoner holding the axioms plus every fact visible in `scope`.

        ponytail: loads all visible facts; switch to touched-entities + one hop when the store grows.
        """
        reasoner = OntologyReasoner(self.ontology_path, SCHEMA)
        if facts is None:
            facts = [f for f in self._validation_facts(scope) if f.id not in skip]
        with reasoner.onto:
            individuals: dict[int, Thing] = {}

            def individual(entity_id: int, name: str) -> Thing:
                if entity_id not in individuals:
                    individuals[entity_id] = Thing(f"ent_{entity_id}")
                    individuals[entity_id].label = [name]
                return individuals[entity_id]

            for entity_id, name in self.store.entities():
                individual(entity_id, name)  # all known entities exist, even when none of their facts are visible
            for f in facts:
                prop = getattr(reasoner.onto, f.predicate, None)
                if not (isinstance(prop, type) and issubclass(prop, (ObjectProperty, DataProperty))):
                    continue
                subj = individual(f.subject_id, f.subject)
                value = individual(f.object_id, f.object) if f.object_id else f.object
                current = getattr(subj, f.predicate)
                if isinstance(current, list):
                    current.append(value)
                else:
                    setattr(subj, f.predicate, value)
        return reasoner
