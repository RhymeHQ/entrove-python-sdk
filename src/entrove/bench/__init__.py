"""The Entrove bench: a local testing tool for engine agents. Never a hosted service, never a production runtime.

Install it with `pip install 'entrove-sdk[engine,bench]'`, write a `Toolset` for your agent, register it as an entry
point in the group `entrove.toolsets`, and run `entrove-bench` for a web chat with a live trace on
http://127.0.0.1:8765 (`entrove-bench chat` in the terminal, `entrove-bench run` over a dataset). See docs/bench.md.

What the bench guarantees, for every toolset:
- the web chat binds 127.0.0.1 only, and only its own page may start a turn;
- every write goes to a dry-run sink (`Turn.sink`); a toolset that does not set `supports_dry_run` is refused;
- a toolset whose `ModelSpec` the bench can't build (a provider or region) is refused, unless it builds its own models;
- the bench holds the claim, and redacts what it sends: the claim's request, and each activity through
  `redact_activity` before `claim.finish`;
- keys stay out of the page, the trace and its error lines.

The public surface:
- `Toolset`, the plug-in interface, with `AgentSpec`, `ModelSpec` and `Models`;
- `Chosen`, `Stop` and `Done`, what `Toolset.intake` returns;
- `Turn` (what the toolset reads in a turn), its `StoredTicket` and their `Comment`s, `DryRunSink` (where its commit
  writes), `IntakeContext` and `default_intake`;
- `Dataset` and `DatasetTicket` (what a backend and `Toolset.customers` read);
- `Unsupported`, raised when the bench refuses to run a toolset as asked;
- `toolsets()` and `get_toolset(name)`, the installed toolsets.
"""

try:
    import dotenv  # noqa: F401
    import pydantic_ai  # noqa: F401
except ModuleNotFoundError as e:
    raise ModuleNotFoundError(
        f"entrove.bench needs the bench extra: pip install 'entrove-sdk[engine,bench]' ({e})"
    ) from e

from .datasets import Dataset, DatasetTicket
from .env import Unsupported
from .pipeline import IntakeContext, Turn, default_intake
from .tickets import Comment, DryRunSink, StoredTicket
from .toolset import AgentSpec, Chosen, Done, Models, ModelSpec, Stop, Toolset, get_toolset, toolsets

__all__ = [
    "AgentSpec",
    "Comment",
    "Chosen",
    "Dataset",
    "DatasetTicket",
    "Done",
    "DryRunSink",
    "IntakeContext",
    "ModelSpec",
    "Models",
    "Stop",
    "StoredTicket",
    "Toolset",
    "Turn",
    "Unsupported",
    "default_intake",
    "get_toolset",
    "toolsets",
]
