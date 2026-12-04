# llm-ontomem — Design

Ontology-backed fact memory for LLM agents. Writes are gated by
[llm-ontocheck](../../llm-ontocheck) so the memory sticks to what it knows
to be true and stays open for everything it doesn't.

## Goals

- Store general agent facts (people, projects, tools, preferences, decisions) as entities and triples.
- Where the memory "knows the truth", it holds that line: conflicting writes do not overwrite it.
- Stay expandable: unknown predicates and classes are accepted, but are never presented as verified.
- Every fact carries its trust tier, source and validity time, so a consumer can tell "verified" from "probably".

## Non-goals

- No automatic ontology changes. Promotion into the core ontology is human-approved (same rule as ontocheck).
- No graph database. SQLite until recursive CTEs measurably fall short.
- No LLM-initiated pinning.

## Trust tiers

| Tier | Meaning | Written by | On conflict |
|---|---|---|---|
| **Axioms** | Core ontology (OWL): disjointness, functional properties, domain/range | Human, by editing the ontology | Never changed automatically. Conflicting writes are quarantined. |
| **Pinned** | Facts the user declared true | User only, via explicit `pin` | Treated as ABox facts in the reasoner. Conflicting writes are quarantined, never superseded. |
| **Verified** | Passed ontocheck against axioms and pins | `remember` | A newer verified fact supersedes the old one if the ontology allows it. |
| **Open** | Predicate or class not covered by the ontology, so nothing could be checked | `remember` | No conflict can be detected, so nothing supersedes. Facts accumulate, since an unknown predicate may be multi-valued. An identical rewrite is `unchanged`. A stale open fact is removed with `retire`. After promotion into the core ontology, re-validation applies (see "Expansion"). |
| **Quarantined** | Rejected by the reasoner | System | Held with explanation until reviewed. |

Pinning rule: **only the user pins.** The LLM may call `propose_pin`, which
creates a pending request, but it cannot pin. This prevents the model from
cementing its own hallucinations as truth.

## Architecture

```
agent ──► MCP server (remember / recall / pin / ...)
              │
              ▼
        write pipeline
   triples ─► entity resolution ─► ontocheck validator ─┬─ consistent ─► facts (verified | open)
   (from agent)  (aliases)           (axioms + pinned)   └─ conflict ───► quarantine
              │
              ▼
        SQLite (entities, facts, quarantine, pin_requests)
```

- ontocheck is used through its MCP server or as an imported package. It is not copied.
- Both projects are Python.
- ontocheck's `core/memory.py` is case memory (query → error → correction). ontomem is fact memory. Corrections from ontocheck flow into ontomem as `source=correction`.

## Data model (SQLite)

```
entities(id, name, norm)
aliases(entity_id, alias, norm)
facts(id, subject_id, predicate, object, object_is_entity,
      tier,            -- pinned | verified | open
      scope,           -- 'global' | 'project:<name>'
      valid_from, valid_to,   -- valid_to NULL = current
      source,          -- user | llm | correction | import
      evidence,        -- optional quote or reason supplied by the caller
      superseded_by)
quarantine(id, triple_json, scope,
           kind,               -- conflicting_value | inconsistent_ontology | possible_duplicate
           message,            -- shown in review and returned to the agent
           explanation_level,  -- exact | axiom_only | suspects
           violated_axiom,     -- nullable, e.g. functional / inverse-functional property
           conflicting_fact_id,-- nullable
           status,     -- pending | resolved | discarded
           created_at, resolved_at)
pin_requests(id, fact_id, proposed_by, status, created_at)
audit_log(id, ts, action, ref_id, scope)   -- retire | purge | replace. No fact content.
```

Optional later: `sqlite-vec` embeddings on facts for fuzzy entry points.

## Write semantics

1. Receive triples from the caller (no extraction step). Resolve entities (dedup against `entities` and aliases).
2. Resolve the write's scope (see "Scope"). Validate the triples against axioms plus the pinned and current verified facts visible in that scope.
3. Outcome:
   - **Violates axiom or conflicts with a pinned fact:** quarantine. Nothing is stored in `facts`.
   - **Conflicts only with a non-pinned fact** (for example a functional property changed): supersede. Set the old `valid_to`, link `superseded_by`, store the new one.
   - **Predicate or class unknown to the ontology:** store as `open`.
   - **Otherwise:** store as `verified`.
4. OWL has no time model. ontomem owns time. The reasoner only ever sees the current snapshot.

## Read semantics

`recall(query, scope?)` returns facts from the current scope plus `global`, with tier, source, scope and validity. Ranking: pinned > verified > open. A project fact ranks before a global fact on the same subject and predicate, and both are shown, so a project fact can never silently mask a global one.
Retrieval is hybrid: lexical or embedding match picks entry entities, then a 1–2 hop graph expansion.
Superseded, retired and quarantined facts are excluded unless `include_history=true`.

## Expansion (open → core)

- Track open predicates and classes by frequency.
- Candidates above a threshold are flagged for review. A human approves and edits the ontology.
- After a promotion, re-validate all open facts of the affected predicate. Any that now conflict move to quarantine.
- Re-validate everything whenever the ontology file changes (a cheap hash check on startup).

## Starter core ontology

Small on purpose.

- Classes: `Agent`, `Person`, `Project`, `Tool`, `Preference`, `Decision` (`Person` and `Project` disjoint).
- Properties: `worksOn`, `prefers`, `decidedBy`, `uses`.
- Functional: `employer`, `primaryLanguage` (these give the reasoner something to enforce).
- Everything else goes to the open layer.

## MCP surface

| Tool | Who | Effect |
|---|---|---|
| `get_schema()` | agent | lists core classes and predicates so the agent prefers known ones |
| `remember(triples, scope?)` | agent | write pipeline above. Returns one outcome per triple: `verified`, `open`, `superseded <id>`, `unchanged` (identical current fact already exists) or `quarantined <reason>` |
| `recall(query, include_history?)` | agent | tiered retrieval |
| `propose_pin(fact_id)` | agent | creates pending pin request. **Deferred**: ships together with a user-side approval command, so no tool exists without a way to act on it. |
| `pin(fact_id)` | **user only** | sets tier=pinned. Rejected if it conflicts with axioms or existing pins. Unpinned facts it contradicts are retired into quarantine. |
| `promote(fact_id)` | **user only** | moves a project fact to `global`. Validated against global facts first. A conflict goes to quarantine. |
| `retire(fact_id)` / `unretire(fact_id)` | **user only** | reversible "no longer true". See "Forgetting". |
| `purge(fact_id)` | **user only** | irreversible delete including content. See "Forgetting". |
| `review_quarantine(scope?)` | user | list pending quarantined writes, optionally filtered by scope |
| `resolve_quarantine(id, discard\|replace\|merge\|new)` | user | see "Quarantine review". Ontology edits happen in the file, then `revalidate`. |

"User only" is enforced outside the model's tool access: `pin` and `resolve_quarantine` are exposed via a CLI or a separate MCP server that is not added to the agent's allowed tools.

## Risks

- **Ontology coverage bounds quality.** OWL is open-world, so it only catches contradictions. Uncovered facts pass as `open`.
- **Extraction errors and duplicate entities.** Entity resolution is the main quality lever, so it ships in the first version with alias tracking.
- **Quarantine growth.** Needs a review UI or CLI, otherwise it becomes a graveyard.
- **Reasoner latency on large fact sets.** Validate only the subgraph around the incoming triples, not the full store.

## Decisions

### Scope

One DB per user (single user, local file, e.g. `~/.ontomem/mem.db`). Multi-user is out of scope.
Facts carry `scope`: `global` or `project:<name>`. Entities and the ontology file are shared across scopes.

- **Why not one DB per project:** shared entities and global facts (employer, preferences) would be duplicated, and entity resolution would break.
- **Why not a flat global store:** project facts would clash. `primaryLanguage` can differ per project, and a cross-project functional check would quarantine valid writes.
- **Default scope:** if `remember` omits `scope`, the server uses the current project, derived from the working directory (git root name), falling back to `global` when there is none. A wrong guess stays contained, and widening to global is a deliberate user step via `promote`.
- **Validation neighborhood:** axioms, global pinned facts, plus facts in the write's own scope. A project write is never checked against other projects. A global write is checked against global facts only.
- **Supersede** only happens within one scope. A project fact never supersedes a global one, or the reverse.
- **Pins** take the scope of their fact. A global pin binds everywhere, a project pin binds inside that project.
- **Promotion:** `promote(fact_id)` (user only) moves a project fact to `global` after validating it against global facts.
- Quarantine items carry their scope, and the review CLI can filter by it.

### Reasoner scope per write

Per write, load into the reasoner: axioms, all pinned facts visible in the write's scope, and the current
facts of the entities touched by the incoming triples plus one hop out.
A conflict needs a shared entity or functional property, so this matches a full
check at a cost that depends on neighborhood size, not store size.

### Entity resolution (runs before validation)

The reasoner cannot tell that "Markus", "mamo" and "Markus Modzelewski" are one
individual, so `employer(mamo, Acme)` would pass against a pinned
`employer(Markus, BTC)`. Names must resolve to one entity first.

- Prototype: normalize (lowercase, trim), exact match on `entities.name` and `aliases`.
- Ambiguous match: quarantine with reason `possible_duplicate` and the candidates listed.
- Later: embeddings or LLM-assisted merge suggestions, always approved by the user.
- ontocheck already has a fuzzy entity resolution plan (`docs/superpowers/plans/2026-08-09-fuzzy-entity-resolution.md`). Reuse it instead of building a second one.

### Quarantine explanations

ontocheck's violation kinds differ in how much they explain:

| Kind | Message | Severity |
|---|---|---|
| `conflicting_value` | Names subject, predicate, old and new value (functional and inverse-functional) | contradiction |
| `inconsistent_ontology` | Blank. HermiT raises with no message (disjointness, restrictions, domain/range). | contradiction |
| `unknown_individual`, `unknown_predicate`, `mapping_error` | Clear | unverifiable |

Rules:

1. **Quarantine only contradictions.** `unknown_predicate` and `unknown_individual` mean the ontology has no opinion, so those triples go to the `open` tier. ontomem creates individuals itself before validating. The only other quarantine reason is `possible_duplicate`.
2. **`conflicting_value`:** store ontocheck's message verbatim, `explanation_level = exact`. ontomem adds `conflicting_fact_id` (found by lookup), the violated axiom, and the conflicting fact's tier. The tier decides whether `replace` is offered.
3. **`inconsistent_ontology`:** re-validate the candidate against the axioms only (no pinned facts, no neighborhood). This is one extra HermiT run, only for rejected writes.
   - Still inconsistent: axiom violation. Message "violates ontology axioms", `explanation_level = axiom_only`. Review offers discard and skip only.
   - Consistent: conflict with existing facts. Message "conflicts with existing facts", `explanation_level = suspects`. The pinned facts in the neighborhood are listed as suspects, and `replace` is offered.
4. The same message text goes back to the agent in the `remember` result.
5. **Deferred:** isolating the single culprit fact for blank inconsistencies (delta-debugging, one HermiT run per suspect). Add it only if the suspects list proves too vague in review.

### Quarantine review (prototype: CLI)

`ontomem review` shows one pending item at a time with reason, conflicting fact and source:

- `(d)iscard`: mark discarded, keep for audit.
- `(r)eplace`: only for conflicts with a pinned fact. The user declares the new fact the truth. The old pin is superseded and the new fact pinned. Needs a confirmation prompt. This is the only path that overrides a pin.
- `(s)kip`: stays pending.
- Axiom violations: discard or skip only. The ontology is changed by editing the file, then `ontomem revalidate` re-runs pending items.
- `possible_duplicate`: `(m)erge into <candidate>` adds an alias and re-runs the write, `(n)ew entity` creates a separate one.

### Input to `remember`: structured triples only (first prototype)

`remember(triples=[{subject, predicate, object, evidence?}])`.

- The caller is already an LLM and emits the triples itself. No second LLM call per write, and extraction errors stay visible to the caller instead of hiding inside the memory.
- ontocheck's extractor is built for citations. A general-agent extractor needs its own prompt and benchmarking, which waits until the gate is proven.
- Easier to test: triples in, tier and quarantine out, no LLM needed.
- `get_schema()` gives the agent the core predicates. Unknown predicates are still accepted and stored as `open`.
- `evidence` is stored as provenance and shown during quarantine review.
- Later add-on: `remember_text(text)` runs a general extractor and feeds the same pipeline. No gate changes needed.

### Individual distinctness (tested 2026-12-04)

Experiment against ontocheck's `OntologyReasoner` and a functional `employer` property
(`Markus employer BTC`, then a second value `Acme`):

| Path | Result |
|---|---|
| HermiT alone, individuals not asserted different | **Consistent.** Reasoner infers BTC `sameAs` Acme. The conflict is missed. |
| HermiT + `AllDifferent([BTC, Acme])` | Inconsistent. Conflict caught. |
| ontocheck `add_candidate_triple` | **Caught** (`ConflictingValueError`). It compares against the value already on the individual in Python, before HermiT runs. |

So the main write path is safe today, because ontocheck's Python pre-check catches functional conflicts.
HermiT alone is blind to them. Consequences for ontomem:

- Always go through ontocheck's `validate_triples` / `add_candidate_triple`. Never call HermiT alone for functional-property checks.
- Defense in depth: assert `AllDifferent` over the individuals loaded into the neighborhood snapshot before reasoning. This also makes cardinality restrictions work.
- `ConflictingValueError` does not say whether the conflicting fact is pinned. ontomem looks up the conflicting fact's tier itself and decides: pinned means quarantine, non-pinned means supersede.
- Test script: not in either repo yet. Add it as an ontomem test when the code exists.

### Forgetting

Two user-only commands. The agent cannot forget anything and has no `propose_forget`.
A deletion request goes through the user, as with pins. It is an easy add-on if needed.

**`retire <fact_id>`** (reversible, the default): for "no longer true" with no replacement.
- Sets `valid_to` and leaves `superseded_by` NULL. That combination means retired, so no new column is needed.
- The fact leaves recall and stops binding in validation. Evidence and history stay.
- `unretire` clears `valid_to` (only for a fact that was retired, not superseded).

**`purge <fact_id>`** (irreversible, confirmation prompt): for "delete this, including its content".
- Deletes the fact and every other version in its supersede chain (same subject, predicate and scope), including their `evidence`.
- Deletes quarantine items whose triple or `conflicting_fact_id` refers to it.
- Deletes entities left with no facts, along with their aliases.
- Leaves only an `audit_log` row (timestamp, action, scope, id), with no content.
- **No tombstone.** Nothing stops the agent from writing the same fact again after a purge, because blocking it would require storing the triple and would defeat the purge. Accepted for the prototype. If re-learning becomes a problem, add a `suppress` list as an explicit, visible opt-in.

**Shared rules:**
- **Pinned facts:** retire and purge need an extra confirmation, because the pin stops binding. The command lists the pending quarantine items that this pin blocked and offers `revalidate`.
- **Scope:** both commands work inside one scope (`--scope`). Purging a global fact does not touch project facts.
- **`audit_log`** records the destructive user actions: retire, purge and replace. Pin and promote history is already visible in `facts`.

### Success measure

A deterministic benchmark on the gate, plus one hard invariant. No LLM in the loop for v1,
because the input is triples. Follows the pattern of ontocheck's `benchmark/`: a fixed case
set with an expected outcome per case, and a report that prints the metrics and lists failing cases.

**Headline invariant:** after any sequence of writes, `recall` returns every pinned fact unchanged,
and no verified or open fact contradicts a pin or an axiom. A fuzz test covers it: random write
sequences with injected conflicts, invariant asserted after each step.

| Metric | Definition | Target |
|---|---|---|
| Conflict catch rate | Writes conflicting with a pin or axiom that end quarantined, over all such writes | 100% |
| False rejection rate | Valid writes (new fact, legitimate update, unknown predicate) that get quarantined | 0% |
| Supersede correctness | Updates to non-pinned facts that supersede exactly the right old fact, history intact | 100% |
| Duplicate handling | Aliased writes ("mamo" vs "Markus") that resolve or quarantine as `possible_duplicate`, not silently split | 100% on the case set |
| Tier honesty | Unknown-predicate writes stored as `open`, never `verified` | 100% |
| Scope isolation | Same functional predicate in two projects without a false conflict, and a project write against a global pin still caught | 100% |

Targets are hard on purpose. A missed conflict breaks the core promise, and a false rejection gets
the gate disabled. Any failure points at a concrete bug rather than noise. Duplicate handling is
100% only on the fixed case set, since real-world alias coverage will be lower.

Location: `tests/benchmark/cases.py` (one group per metric), a runner that prints the report, and the fuzz test.

**Deferred:** an end-to-end evaluation with a real agent. It would run a multi-session task with and
without the memory and measure contradictions and hallucinated facts. It needs an LLM and is noisy,
so it waits until the gate is proven.

## Open questions

None at the moment.

## Prototype status (gate)

Implemented in `ontomem/` with tests in `tests/test_gate.py`, at two seams: `Gate.remember` and `Store.recall`.
Run: `.venv/bin/python -m pytest` (needs Java for HermiT; ontocheck found via `ONTOCHECK_PATH`, default `../llm-ontocheck`).

Covered: verified, superseded (unpinned conflict), quarantined (pinned conflict, cardinality conflict, axiom violation), open (unknown predicate), unchanged (identical rewrite), alias resolution (an alias binds like the entity's own name), `possible_duplicate` (partial name of a known entity), pin validation (`Gate.pin` rejects a pin that violates the axioms or contradicts an existing pin, including across scopes), quarantine review (see below), scope isolation (two projects don't conflict, a project write is checked against global pins, a global write ignores project facts).

Findings during implementation:
- `AllDifferent` must be asserted **after** the candidate's new individuals are added, otherwise the new individual can be inferred equal to an existing one. The cardinality test fails with `verified` when the guard is removed (checked by mutation).
- Same new name as subject and object must map to one individual, otherwise self-references slip past the reasoner.
- `possible_duplicate` rule in the prototype: exact normalized match on name or alias resolves. Otherwise, a name whose tokens are a proper subset or superset of a known name or alias is quarantined ("Markus" vs "Markus Modzelewski"). This also flags "Apollo" vs "Apollo 11", and the user decides. Names with no token overlap ("mamo") are only caught once an alias exists.
- Fixed a deviation from the Scope decision: a project write was validated against all visible global facts and could supersede an unpinned global fact. It is now validated against global pins plus its own project's facts only (`Gate._validation_facts`), and an unpinned global fact is a default a project may override. Found while writing the fuzz generator.
- `Gate.pin` is the public pin path (`Store.mark_pinned` is low-level). A pin is validated against the axioms and the pins it would bind alongside: a global pin against pins in every scope, a project pin against global plus its own project. A successful pin also retires every unpinned fact it contradicts (global pin: all scopes, project pin: its project) and adds a quarantine entry naming the pin, so no current fact contradicts a pin after any write or pin. Retired facts can be restored in review. Only facts sharing the pin's subject are re-checked, so cross-subject conflicts (inverse-functional, disjointness through another entity) still wait for a full `revalidate`.
- Open facts do not supersede each other (decided). An unknown predicate may be multi-valued, so superseding would lose data. The Trust tiers table now says so.

Not built yet: `revalidate`, `retire` / `unretire` / `purge`, `violated_axiom`, inverse-functional conflicts, neighborhood loading (currently loads all visible facts), `propose_pin` with its approval command (the review CLI and the MCP server exist).
Cost: one HermiT run per triple (about 2 s), more on quarantine because of the axioms-only re-check.

### Benchmark and fuzz test

- Benchmark: `.venv/bin/python -m tests.benchmark.run_benchmark` runs `tests/benchmark/cases.py` (28 cases, one group per metric in "Success measure") in parallel processes, prints one line per group and every failing case, and exits 1 on any failure. Checked by mutation: with validation switched off it reports failures in five of six groups.
- Fuzz: `tests/test_invariant.py` runs seeded random sequences of writes, pins, injected conflicts and axiom violations across three scopes, and asserts after every step that pinned facts are unchanged and nothing current contradicts a pin. Defaults are 3 seeds x 12 steps (about a minute). Scale with `ONTOMEM_FUZZ_SEEDS` and `ONTOMEM_FUZZ_STEPS`. Checked by mutation: with validation off it fails at step 7.
- First fuzz version (12 seeds x 20 steps) passed, yet a hand-built sequence broke the invariant: a project fact contradicting a later global pin. The generator never produced that sequence. A `diverge` action (same subject and predicate, other value, other scope, then pin) was added. With pin enforcement disabled it fails 4 of 6 seeds within 3-7 steps. With enforcement on, 8 seeds x 20 steps pass. Lesson: a passing fuzz run only means something once a mutation shows it can fail for that bug.
- The invariant checker covers single-valued predicates only (`employer`, `primaryLanguage`, `hasLead`), not arbitrary axiom violations.

### Review CLI (built)

`python -m ontomem review [--home DIR] [--scope SCOPE]` walks the pending quarantine items one at a time
(default home `~/.ontomem`, holding `mem.db` and `core.owl`, which is built if missing). It is a thin wrapper:

- `Gate.resolve(quarantine_id, action, candidate=None)` does the work: `discard`, `replace`, `merge`, `new`. `Gate.duplicate_candidates(item)` lists merge candidates.
- `run_review(gate, ask, say, scope=None)` is the interactive loop, with input and output injected so tests script the answers.
- Actions offered per item: conflicts with a pinned fact get discard, replace, skip, quit. `possible_duplicate` gets discard, merge, new entity, skip, quit. Everything else (axiom violations, suspects) gets discard, skip, quit. Unavailable choices are refused with a message.
- `replace` needs a typed `yes` that names the pin and its scope. The new fact becomes the pinned truth **in the old pin's scope** (decided), the old pin is superseded, contradicting unpinned facts are retired into quarantine, and the action is written to `audit_log`. It is re-validated against the remaining pins and axioms first, and refused (item stays pending) if it still conflicts.
- `merge` adds an alias for the quarantined name to a listed candidate and re-runs the write. `new` re-runs it with that name accepted as a separate entity.
- Closed stdin counts as quit, so a piped run can never loop forever.
- Not built: `revalidate`, and the `audit_log` entries for retire and purge (those commands do not exist yet).

### MCP server (built)

`python -m ontomem.mcp_server` (stdio, FastMCP). Environment: `ONTOMEM_HOME` (default `~/.ontomem`, shared with the review CLI through `ontomem/home.py`) and `ONTOMEM_SCOPE`.

- Registers exactly `get_schema`, `remember` and `recall`. A test lists the registered tools and fails if anything else appears, which guards the rule that pinning, resolving quarantine, retiring and purging are user actions only.
- The tool logic lives in `ontomem/tools.py` (`MemoryTools`) as plain functions over a `Gate`. `mcp_server.py` is a thin registration layer whose docstrings are what the agent reads.
- Input is validated at the boundary before anything is stored: triples must be objects with non-empty string `subject`, `predicate`, `object` and an optional string `evidence`; unknown keys are refused (so an agent cannot claim `tier: pinned`); scope must be `global` or `project:<name>`; `limit` is 1 to 100. A bad call returns an MCP error and stores nothing.
- Default scope when `remember` or `recall` omit one: `ONTOMEM_SCOPE`, else `project:<name of the git root of the working directory>`, else `global`.
- `recall(query)` retrieval: entities whose name or alias is wholly mentioned in the query, or is a partial name the query contains ("Markus" for "Markus Modzelewski"), are the entry points. Facts touching them come first, then facts touching entities one link away (one hop, no further). Within each group: pinned, verified, open, then project facts before global ones, then oldest first. A project fact is listed next to the global fact on the same subject and predicate, never instead of it. An empty query lists everything visible. `include_history` adds superseded and retired facts with `current: false`.
- Checked once over real stdio with an MCP client: tool list, remember, recall, and a `tier` claim refused with an error.
