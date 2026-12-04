"""SQLite store: entities, facts, quarantine. The only place that touches SQL."""

import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS entities (id INTEGER PRIMARY KEY, name TEXT NOT NULL, norm TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS aliases (entity_id INTEGER NOT NULL, alias TEXT NOT NULL, norm TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS facts (
  id INTEGER PRIMARY KEY,
  subject_id INTEGER NOT NULL,
  predicate TEXT NOT NULL,
  object TEXT NOT NULL,            -- entity id as text when object_is_entity, else the literal
  object_is_entity INTEGER NOT NULL,
  tier TEXT NOT NULL,              -- pinned | verified | open
  scope TEXT NOT NULL,             -- 'global' | 'project:<name>'
  valid_to TEXT,                   -- NULL = current
  superseded_by INTEGER,
  evidence TEXT
);
CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY,
  ts TEXT NOT NULL DEFAULT (datetime('now')),
  action TEXT NOT NULL,            -- retire | purge | replace. No fact content.
  ref_id INTEGER,
  scope TEXT
);
CREATE TABLE IF NOT EXISTS quarantine (
  id INTEGER PRIMARY KEY,
  triple_json TEXT NOT NULL,
  scope TEXT NOT NULL,
  kind TEXT NOT NULL,              -- conflicting_value | inconsistent_ontology | possible_duplicate
  message TEXT NOT NULL,
  explanation_level TEXT NOT NULL, -- exact | axiom_only | suspects
  violated_axiom TEXT,
  conflicting_fact_id INTEGER,
  status TEXT NOT NULL DEFAULT 'pending',  -- pending | resolved | discarded
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  resolved_at TEXT
);
"""


@dataclass
class Fact:
    id: int
    subject_id: int
    subject: str
    predicate: str
    object: str  # entity name or literal
    object_id: int | None
    tier: str
    scope: str
    superseded_by: int | None = None
    valid_to: str | None = None


@dataclass
class QuarantineItem:
    id: int
    triple_json: str
    scope: str
    kind: str
    message: str
    explanation_level: str
    conflicting_fact_id: int | None
    status: str


@dataclass
class AuditEntry:
    id: int
    ts: str
    action: str
    ref_id: int | None
    scope: str | None


def normalize(name: str) -> str:
    return re.sub(r"\s+", " ", name.strip().lower())


class Store:
    def __init__(self, path: Path):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def find_entity(self, name: str) -> int | None:
        norm = normalize(name)
        row = self.db.execute(
            "SELECT id FROM entities WHERE norm = ? UNION SELECT entity_id FROM aliases WHERE norm = ?", (norm, norm)
        ).fetchone()
        return row["id"] if row else None

    def add_alias(self, entity_name: str, alias: str) -> None:
        entity_id = self.find_entity(entity_name)
        if entity_id is None:
            raise ValueError(f"Unknown entity: {entity_name}")
        self.db.execute(
            "INSERT INTO aliases (entity_id, alias, norm) VALUES (?, ?, ?)", (entity_id, alias.strip(), normalize(alias))
        )
        self.db.commit()

    def add_entity(self, name: str) -> int:
        cur = self.db.execute("INSERT INTO entities (name, norm) VALUES (?, ?)", (name.strip(), normalize(name)))
        self.db.commit()
        return cur.lastrowid

    def add_fact(
        self, subject_id: int, predicate: str, obj: str, object_is_entity: bool, tier: str, scope: str,
        evidence: str | None = None,
    ) -> int:
        cur = self.db.execute(
            "INSERT INTO facts (subject_id, predicate, object, object_is_entity, tier, scope, evidence) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (subject_id, predicate, obj, int(object_is_entity), tier, scope, evidence),
        )
        self.db.commit()
        return cur.lastrowid

    def _facts(self, where: str, params: tuple, include_history: bool = False) -> list[Fact]:
        rows = self.db.execute(
            "SELECT f.*, s.name AS subject_name, o.name AS object_name FROM facts f "
            "JOIN entities s ON s.id = f.subject_id "
            "LEFT JOIN entities o ON f.object_is_entity AND o.id = CAST(f.object AS INTEGER) "
            f"WHERE {'1' if include_history else 'f.valid_to IS NULL'} AND {where} ORDER BY f.id",
            params,
        ).fetchall()
        return [
            Fact(
                id=r["id"], subject_id=r["subject_id"], subject=r["subject_name"], predicate=r["predicate"],
                object=r["object_name"] if r["object_is_entity"] else r["object"],
                object_id=int(r["object"]) if r["object_is_entity"] else None,
                tier=r["tier"], scope=r["scope"], superseded_by=r["superseded_by"],
                valid_to=r["valid_to"],
            )
            for r in rows
        ]

    def recall(self, scope: str = "global", include_history: bool = False) -> list[Fact]:
        """Current facts visible in `scope`: that scope plus global. History adds superseded and retired ones."""
        return self._facts("f.scope IN ('global', ?)", (scope,), include_history)

    def recall_current(self, scope: str | None = None) -> list[Fact]:
        """Current facts stored in exactly `scope` (None = every scope), without the global fallback."""
        if scope is None:
            return self._facts("1", ())
        return self._facts("f.scope = ?", (scope,))

    def pinned(self, scope: str | None = None) -> list[Fact]:
        """Current pinned facts visible in `scope`. scope=None means every scope (what a global pin binds)."""
        if scope is None:
            return self._facts("f.tier = 'pinned'", ())
        return self._facts("f.tier = 'pinned' AND f.scope IN ('global', ?)", (scope,))

    def get_fact(self, fact_id: int) -> Fact | None:
        return next(iter(self._facts("f.id = ?", (fact_id,))), None)

    def supersede(self, old_id: int, new_id: int) -> None:
        self.db.execute(
            "UPDATE facts SET valid_to = datetime('now'), superseded_by = ? WHERE id = ?", (new_id, old_id)
        )
        self.db.commit()

    def entities(self) -> list[tuple[int, str]]:
        return [(r["id"], r["name"]) for r in self.db.execute("SELECT id, name FROM entities ORDER BY id")]

    def mark_pinned(self, fact_id: int) -> None:
        """Low-level tier change. Callers validate first: use Gate.pin."""
        self.db.execute("UPDATE facts SET tier = 'pinned' WHERE id = ?", (fact_id,))
        self.db.commit()

    def add_quarantine(
        self, triple_json: str, scope: str, kind: str, message: str, explanation_level: str,
        conflicting_fact_id: int | None = None, violated_axiom: str | None = None,
    ) -> int:
        cur = self.db.execute(
            "INSERT INTO quarantine (triple_json, scope, kind, message, explanation_level, violated_axiom, "
            "conflicting_fact_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (triple_json, scope, kind, message, explanation_level, violated_axiom, conflicting_fact_id),
        )
        self.db.commit()
        return cur.lastrowid

    def similar_entities(self, name: str) -> list[str]:
        """Known entities whose name or alias is a proper token subset or superset of `name`."""
        tokens = set(normalize(name).split())
        rows = self.db.execute(
            "SELECT name AS label, norm FROM entities UNION ALL "
            "SELECT e.name, a.norm FROM aliases a JOIN entities e ON e.id = a.entity_id"
        ).fetchall()
        found = {r["label"] for r in rows if (other := set(r["norm"].split())) < tokens or tokens < other}
        return sorted(found)

    def retire(self, fact_id: int) -> None:
        """Remove a fact from the current view without replacing it: valid_to set, superseded_by stays NULL."""
        self.db.execute("UPDATE facts SET valid_to = datetime('now') WHERE id = ?", (fact_id,))
        self.db.commit()

    def quarantine(self, status: str = "pending") -> list[QuarantineItem]:
        rows = self.db.execute("SELECT * FROM quarantine WHERE status = ? ORDER BY id", (status,)).fetchall()
        return [
            QuarantineItem(
                r["id"], r["triple_json"], r["scope"], r["kind"], r["message"], r["explanation_level"],
                r["conflicting_fact_id"], r["status"],
            )
            for r in rows
        ]

    def get_quarantine(self, quarantine_id: int) -> QuarantineItem | None:
        return next((i for i in self.quarantine("pending") if i.id == quarantine_id), None)

    def set_quarantine_status(self, quarantine_id: int, status: str) -> None:
        self.db.execute(
            "UPDATE quarantine SET status = ?, resolved_at = datetime('now') WHERE id = ?", (status, quarantine_id)
        )
        self.db.commit()

    def log_action(self, action: str, ref_id: int | None, scope: str | None) -> None:
        self.db.execute("INSERT INTO audit_log (action, ref_id, scope) VALUES (?, ?, ?)", (action, ref_id, scope))
        self.db.commit()

    def audit_log(self) -> list[AuditEntry]:
        rows = self.db.execute("SELECT * FROM audit_log ORDER BY id").fetchall()
        return [AuditEntry(r["id"], r["ts"], r["action"], r["ref_id"], r["scope"]) for r in rows]

    def entity_labels(self) -> dict[int, list[str]]:
        """Every entity's name plus its aliases, keyed by entity id."""
        labels = {i: [n] for i, n in self.entities()}
        for r in self.db.execute("SELECT entity_id, alias FROM aliases"):
            labels[r["entity_id"]].append(r["alias"])
        return labels
