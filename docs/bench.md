# The local test bench: toolsets and datasets

`entrove.bench` is a **local testing tool** for agents built on `entrove.engine`. It runs your agent's turns, one
customer message at a time, against a dataset and a local help desk, and shows each turn's claim, intake, workflow,
tool calls and final action as they happen. It is never a hosted service and never a production runtime: it binds
127.0.0.1 only, and every write your agent makes goes to a dry-run sink.

```sh
pip install 'entrove-sdk[engine,bench]'
entrove-bench                      # the web chat on http://127.0.0.1:8765
entrove-bench chat                 # the same, in the terminal
entrove-bench run --out run.json   # every dataset ticket for the agent, one row each
```

`chat` and `run` take `--toolset` and `--agent` (each defaults to the only one installed), `--data <dataset>`, and
`--env <name>` to also load `.env.<name>`. The bench loads `.env` from the working directory; the shell wins over
`.env.<name>`, which wins over `.env`.

Your agent plugs in as a **toolset**: a subclass of `entrove.bench.Toolset`, registered as an entry point. The bench
owns the turn's plumbing; the toolset owns everything about the agent.

| The bench owns | The toolset owns |
|---|---|
| the claim and its lease | its tools and final actions (`registry`) |
| intake by default (summarize, `search_intents`, classify) | its deps (`make_deps`) |
| `get_workflow` with the toolset's manifest | final-action checks, `enforce`, `fallback_action`, the prompt |
| `run_turn` and the live trace | `commit`, through `turn.sink` only |
| redacting and posting the activity | completing the activity (`complete_activity`) |
| the local help desk and the dry-run sink | its data: systems, backends, datasets |

The toolset never sees the claim. It is held outside `Turn` and the deps, so every activity the bench posts goes
through one posting point: `redact_activity`, then `claim.finish`. The ticket the claim sends is redacted too. A
custom `intake` gets the client (`IntakeContext.client`): anything it sends itself is its own to redact.

## Registering a toolset

```toml
# your package's pyproject.toml
[project.entry-points."entrove.toolsets"]
hello = "hello_toolset:TOOLSET"
```

`entrove.bench.toolsets()` loads every entry point in the group `entrove.toolsets`; each is a `Toolset` instance,
keyed by its `name`. Install your package into the same environment as the bench (`uv add --editable .`, or a path
dependency) and `entrove-bench` lists it. [`examples/hello_toolset`](../examples/hello_toolset) is a complete one: two
tools, one final action, a three-ticket dataset and recorded workflows, so it runs without an Entrove agent.

## The `Toolset` interface

Override what you need; everything marked *default* has a working default.

| Member | What |
|---|---|
| `name`, `title`, `description` | identity, shown in the pickers |
| `agents: dict[str, AgentSpec]` | the Entrove agents it serves: `key_env` (the env var holding that agent's key, or `None` to run offline on `recordings`), the default `dataset`, a description |
| `models: ModelSpec` | provider, loop and intake model ids, and a region every model call must stay in. *Default*: OpenRouter, any region |
| `build_models(spec)` | optional: build the models yourself (another provider, behind your own residency guard), returning `Models(loop, intake)` |
| `registry` | its `ToolRegistry`, with its final actions registered |
| `manifest(agent)` | the tools offered to `get_workflow`. *Default*: `registry.manifest()` |
| `final_action_checks`, `enforce`, `fallback_action`, `usage_limits` | the engine profile's hooks. *Defaults*: no checks, no-op enforce, 25 requests and 40 tool calls; `fallback_action` is required |
| `prompt(deps, turn)` | the user message. *Default*: the ticket's facts and its public conversation |
| `adapt_workflow(deps, workflow)` | change the served workflow before the turn runs. *Default*: unchanged |
| `make_deps(turn)` | its own deps, built from the bench's `Turn`. Must have `plan` and `trace` attributes, which the engine sets |
| `precheck(deps, turn)` | before the claim: return a label to skip the turn; nothing is posted. *Default*: none |
| `intake(ctx)` | after the claim: `Chosen(intent)`, `Stop(code)` (ends through `stop_turn` with the toolset's fallback action) or `Done(activity)` (posted as it is, through redaction). *Default*: `default_intake` |
| `commit(deps, plan, result, turn)` | carries out the turn's proposals, **only through `turn.sink`** |
| `complete_activity(deps, result, turn, activity)` | fills its fields on the engine's activity (summary, output, references). The bench has set `mode`, `request`, `intent`, `ask` and `input_text` |
| `present(final_action, terminal)` | how a final action shows in the web chat: `[{"kind": "message", "tag", "text"}]` or `[{"kind": "card", "style", "text"}]`. *Default*: the terminal's `message`, else a card |
| `systems`, `backends`, `datasets_dir` | its data (below) |
| `customers(dataset, agent)` | who the web chat lists, each with a `has` line. *Default*: each ticket requester once |
| `recordings(agent)` | recorded intents and workflows, for an agent with `key_env=None` |
| `supports_dry_run` | must be `True`: see "Writes" |
| `ticket_source`, `claim_prefix` | the activity's request source (*default* `helpdesk`) and the claim key prefix (*default* `hd`; keys are `<prefix>:<ticket>:<comment id>`) |

### One turn

`run_ticket(runtime, number)`:

1. `turn = Turn(...)`, then `deps = toolset.make_deps(turn)`; the bench sets `deps.trace` to its live trace.
2. `precheck`.
3. The claim.
4. `intake`: the toolset's, or the default.
5. `get_workflow(intent, tools=manifest(agent))`, then `adapt_workflow`.
6. `run_turn`, whose `commit` calls `toolset.commit(..., turn)` and whose `record` calls `complete_activity`, then
   `redact_activity`, then `claim.finish`.

An agent with a `key_env` runs against Entrove at `ENTROVE_BASE_URL` with that key, and posts real activities (in
`live` mode). An agent without one runs offline on `AsyncFakeEntrove` with the toolset's `recordings`; its models are
real either way. Set `ENTROVE_APP_URL` to link each posted activity to the Entrove app.

## Writes: always a dry run

The bench runs every toolset with `turn.writes == "dry_run"`, and `commit` must make every write through `turn.sink`:

- `turn.sink.comment(number, body, public=True)` and `turn.sink.status(number, status)` write to the local help desk;
- `turn.sink.write({...})` logs any other write to `writes.jsonl` instead of making it.

A toolset declares `supports_dry_run = True` (the default is `False`), and the bench refuses to run one that has not.
A toolset with real writers wires a sink-backed writer in `make_deps` whenever `turn.writes == "dry_run"`, so nothing
real is written from the bench.

The help desk and the write log live in `./.entrove-bench/<toolset>/` under the working directory, or in
`<TOOLSET>_STATE` if set (e.g. `HELLO_STATE`). The ticket statuses commit sets drive the chat:

- `pending`: waiting on the customer;
- `solved`: the next message opens a new ticket;
- `open`: with a person, so the agent stops replying;
- `hold`: awaiting approval, so the agent stops replying.

## Models and residency

`ModelSpec(provider="openrouter", loop=..., intake=..., region=None)`. `<NAME>_LOOP_MODEL` and `<NAME>_INTAKE_MODEL`
override the ids, e.g. `HELLO_LOOP_MODEL`. The bench builds OpenRouter models from `OPENROUTER_API_KEY`, which
guarantees no region. **It refuses to start a toolset whose spec it cannot satisfy**, with one line saying why, for
example `toolset acme needs vertex in eu; the bench builds: openrouter (any region)`. A toolset that supplies
`build_models` builds its own models and runs its own guard; the bench then uses those models for intake too, so no
model call leaves the toolset's region.

## Data: systems, backends, datasets

- **A system** is one `Protocol` of read-only lookups, e.g. a `LibrarySystem` with `books(query)` and `loan(id)`.
- **A backend** serves systems: `toolset.backends[name](dataset)` returns an implementation. The bench composes one
  object from a backend per system and passes it as `turn.data`, so tools call `deps.data.<method>()` whichever
  backend serves that system. It checks each implementation has its Protocol's methods (bases included), and refuses
  two systems declaring the same method. Each system uses the `fixtures` backend.
- **A dataset** is a folder in the toolset's `datasets_dir`, or in `./datasets/` under the working directory (which may
  add datasets for any toolset, or replace one of the same name):

```
<name>/
  dataset.json        {"name", "toolset", "description", "today": "YYYY-MM-DD"}
  tickets.json        [{"number", "url", "agents": [...], "requester_email", "requester_name", "subject",
                        "messages": [{"author": "customer"|"agent", "body", "attachments": []}],
                        "expect": "<final action>" (optional), "source": {...} (optional, free form)}]
  records/<collection>.json   one list of records per collection; the backend knows each collection's model
```

The tickets are what the web chat lists to replay and what `entrove-bench run` runs; `expect` is the final action a
ticket should end with, shown beside it. `Dataset.records(collection)` loads a collection. Use made-up people and
records: a dataset is test data, never a copy of real tickets.

## The web chat

The pickers are Toolset, Agent, Data and Customer, plus Replay for a dataset ticket. Each browser tab is one session;
each message is one turn, streamed to the page as server-sent events. The server answers only requests to a local host
(127.0.0.1, localhost), and starts a turn only from its own page: a JSON body from its own origin. It shows errors as one line, never a stack trace or a key.
