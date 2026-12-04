# llm-ontomem

A fact memory for LLM agents. Facts are stored as triples (subject, predicate, object). Before a triple is stored, an OWL reasoner checks it against an ontology and against the facts you have pinned as true. A fact you pinned is never overwritten by the agent. A write that contradicts one goes to a quarantine queue for you to review.

The memory is meant to stay open as well. A predicate the ontology does not cover is still stored, labelled `open` instead of `verified`, so the reader can tell what was checked and what was not.

Status: working prototype. The write gate, the SQLite store and the review CLI are built and tested. An MCP server lets an agent use the memory.

## How a write is handled

```
agent -> remember(triples)
           |
           v
   entity resolution        aliases, "Markus" vs "Markus Modzelewski"
           |
           v
   llm-ontocheck validator  axioms + pinned facts + facts in the same scope
           |
           +-- consistent ----> stored as verified (or open, for an unknown predicate)
           +-- update only ----> supersedes the old unpinned fact
           +-- contradiction --> quarantine, with an explanation
```

| Tier | Meaning | Who sets it |
|---|---|---|
| pinned | Declared true. Binds every later write. | You, through `Gate.pin` |
| verified | Passed the reasoner. | `remember` |
| open | The ontology has no opinion, so nothing was checked. Facts accumulate. | `remember` |
| quarantined | Rejected. Held with the reason until you resolve it. | The gate |

Only the user pins. The agent has no way to promote its own claims to truth.

## Requirements

- Python 3.11 or newer
- Java, because the reasoner (HermiT) runs on the JVM
- The sibling `llm-ontocheck` repository, checked out next to this one. Set `ONTOCHECK_PATH` if it lives elsewhere.

```
python3 -m venv .venv
.venv/bin/pip install owlready2 pytest
```

## Usage

```python
from pathlib import Path

from ontomem.gate import Gate, Triple
from ontomem.ontology import build_core
from ontomem.store import Store

store = Store(Path("mem.db"))
gate = Gate(store, build_core(Path("core.owl")))

[fact] = gate.remember([Triple("Alice", "employer", "Acme")])
print(fact.status)                    # verified

gate.pin(fact.fact_id)                # you declare it true

[out] = gate.remember([Triple("Alice", "employer", "Initech")])
print(out.status, out.kind)           # quarantined conflicting_value
print(out.message)                    # 'Alice' already has employer='Acme', but the response claims ...

for f in store.recall():
    print(f.subject, f.predicate, f.object, f.tier)   # Alice employer Acme pinned
```

`remember` returns one outcome per triple:

| Status | Meaning |
|---|---|
| verified | New fact, consistent with the ontology and the pins. |
| open | Unknown predicate. Stored without a check. |
| superseded | Replaced an older unpinned fact. The old one stays in history. |
| unchanged | The same fact was already current. |
| quarantined | Contradicts an axiom or a pin, or may duplicate a known entity. |

### Scopes

Every fact lives in `global` or in `project:<name>`. A project write is checked against global pins and that project's own facts, so two projects can disagree on a value. A global pin binds every project. `recall(scope)` returns that scope plus global.

### Using it from an agent (MCP)

The server speaks MCP over stdio and exposes three tools: `get_schema`, `remember` and `recall`. It has no tool for pinning, resolving quarantine or deleting. Those stay with you, so an agent cannot declare its own claims true. Triples that try to set a tier are refused.

```json
{
  "mcpServers": {
    "ontomem": {
      "command": "/path/to/llm-ontomem/.venv/bin/python",
      "args": ["-m", "ontomem.mcp_server"],
      "cwd": "/path/to/llm-ontomem",
      "env": { "ONTOMEM_HOME": "~/.ontomem" }
    }
  }
}
```

Writes that name no scope go to the project named after the git root of the working directory, or to `global` outside a repository. Set `ONTOMEM_SCOPE` to override that. `recall` takes a query, finds the entities it names, and returns their facts plus the facts of entities one link away. Pinned facts come first, then verified, then open.

### Reviewing quarantine

```
.venv/bin/python -m ontomem review [--home DIR] [--scope SCOPE]
```

The command shows one pending item at a time, with the reason and the pinned fact involved. The home folder defaults to `~/.ontomem` and holds `mem.db` and `core.owl`.

| Action | Offered for | Effect |
|---|---|---|
| discard | every item | Closes it and keeps it for audit. |
| replace | conflict with a pin | After a typed `yes`, the new value becomes the pinned truth in the old pin's scope. |
| merge | possible duplicate | Adds an alias to a known entity and re-runs the write. |
| new entity | possible duplicate | Keeps the name as a separate entity and re-runs the write. |
| skip, quit | every item | |

## Tests

```
.venv/bin/python -m pytest                           # unit tests plus a short fuzz run, about 3 minutes
.venv/bin/python -m tests.benchmark.run_benchmark    # 28 fixed cases in six metric groups, targets are 100%
```

Each write costs one reasoner run of about two seconds, which is why the suite takes minutes. The fuzz test checks, after every step of a random sequence of writes and pins, that pinned facts never change and nothing current contradicts a pin. Scale it with `ONTOMEM_FUZZ_SEEDS` and `ONTOMEM_FUZZ_STEPS`.

## Layout

```
ontomem/
  gate.py       write gate: remember, pin, resolve
  store.py      SQLite store for entities, facts, aliases, quarantine, audit log
  ontology.py   starter core ontology
  review.py     interactive quarantine review loop
  cli.py        the `review` command
  tools.py      the agent-facing tools, with input validation
  mcp_server.py MCP registration of get_schema, remember and recall
  home.py       opens the memory folder (mem.db and core.owl)
tests/
  test_gate.py, test_review.py, test_tools.py, test_mcp_server.py, test_invariant.py
  benchmark/    fixed case set and runner
docs/DESIGN.md  design, decisions and prototype status
```

## Design and open work

`docs/DESIGN.md` records the design decisions, the findings made while building, and what is still missing: `propose_pin` with a way for you to approve it, `revalidate`, `retire` and `purge`, inverse-functional conflicts, and loading only the relevant neighborhood of facts instead of every visible fact.

## License

See `LICENSE`.
