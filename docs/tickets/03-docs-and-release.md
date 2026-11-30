# 03 — README, changelog, release 0.2.0

## README

- Intro: the SDK now both reports activities and reads intents and workflows.
- A new `## Intents and workflows` section, after Activities:
  - The scope: the key needs `workflows:read`; `client.me().key.scopes` shows it.
  - The summary: one or two sentences in any language (the server translates it to English to search), with no personal details (names, emails, order ids). Up to 20 results by default, `limit=` up to 100. With 20 or fewer intents the server returns them all (`strategy == "all"`), so a small agent sees every intent whatever the summary.
  - A full loop example: (summarise the request) → `search_intents(summary)` → (classify among `result.intents`) → `get_workflow(intent.id, tools=[ToolDefinition(...)])` → run `wf.prompt` with the tools in `wf.tools` → `post_activity(Activity(..., intent=intent.id, workflow=wf.workflow_ref()))`.
  - Building a `ToolDefinition` from a function's JSON schema, e.g. from Pydantic (`TypeAdapter(fn).json_schema()`), without tying the SDK to any agent framework.
  - What each error code means and what an agent should do: `intent_not_found` (the intents changed: list them again), `workflow_not_found` (the intent has no workflow yet: hand over), `workflow_not_published` (hand over), `workflow_version_not_found`.
  - Rhyme maps the offered tools onto the workflow's steps: `wf.tools` may be fewer than were offered, and the agent should expose only those. Each `wf.graph.steps[].tools` says which tools a step uses, and a step with `handover` set is where the agent must stop and escalate.
  - The first `get_workflow` for a new workflow version or tool list can take up to about a minute (the server maps the tools with an LLM, then caches the mapping), hence its own `timeout=` (90 s by default). A 503 `tool_mapping_unavailable` is retried automatically.
  - Report the step a turn ended on as the activity's `step` (`StepRef(key=…)`), using `graph.steps[].key`.
  - Caching: `wf.workflow.version_id` identifies the version, so an agent may cache a prompt by intent and version id. The SDK keeps no cache.
- The Testing section: `FakeRhyme(intents=…, workflows=…)`, `intent_searches` and `workflow_requests`.
- The Errors table: add `ConflictError` (409, `workflow_not_published`) and the 503 `tool_mapping_unavailable` code.

## Changelog and version

- `pyproject.toml` `version = "0.2.0"`, then `uv lock`.
- `CHANGELOG.md` `## 0.2.0 (<date>)`: `search_intents` and `get_workflow` on both clients, the new types, the fakes' new attributes, `ConflictError`, the protocol additions (breaking for third-party implementations), and the `workflows:read` requirement.

## Release

Release only after the server endpoints are live on the production instances, so that `get_workflow` never ships before the API it calls. Follow the README's Releasing section.

## Check before release

- `uv run pytest`, `uv run ruff check && uv run ruff format --check`, `uv run pyright` all pass.
- Every README example runs against `FakeRhyme` (add them to a doc-example test if one exists, or a new `tests/test_readme.py`).
- Nothing in the repo names an internal service, host or customer (the repo is public).
