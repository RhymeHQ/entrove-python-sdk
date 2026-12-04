"""Datasets: a named folder of records and replayable tickets, and the data composite tools read through.

    datasets/<name>/
      dataset.json              {"name", "toolset", "description", "today": "YYYY-MM-DD"}
      tickets.json              [{"number", "url", "agents", "requester_email", "requester_name", "subject",
                                  "messages": [{"author", "body", "attachments"}], "expect"?, "source"?}]
      records/<collection>.json one list of records per collection; the toolset's backend knows their models

A toolset keeps its datasets in its `datasets_dir`; a `datasets/` folder in the working directory may add more for any
toolset, or replace one of the same name.
"""

from __future__ import annotations

import json
from datetime import date
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol

from pydantic import BaseModel, Field, PrivateAttr, model_validator

from .env import Unsupported

if TYPE_CHECKING:
    from .toolset import Toolset


class Message(BaseModel):
    author: Literal["customer", "agent"]
    body: str
    attachments: list[str] = Field(default_factory=list)  # what each attachment shows, e.g. "photo: lid cracked"


class DatasetTicket(BaseModel):
    number: int
    url: str
    agents: list[str]  # the agents that serve it
    requester_email: str
    requester_name: str
    subject: str
    messages: list[Message] = Field(min_length=1)

    @model_validator(mode="after")
    def _has_customer_message(self) -> DatasetTicket:
        if not any(m.author == "customer" for m in self.messages):
            raise ValueError(f"ticket {self.number} has no customer message")
        return self

    expect: str | None = None  # the final action it should end with, when known
    source: dict[str, Any] | None = None  # where it comes from (free form, e.g. a seed scenario)


class Dataset(BaseModel):
    name: str
    toolset: str
    description: str = ""
    today: date
    tickets: list[DatasetTicket] = Field(default_factory=list)
    _path: Path = PrivateAttr()
    _records: dict[str, Any] = PrivateAttr(default_factory=dict)

    def ticket(self, number: int) -> DatasetTicket:
        found = next((t for t in self.tickets if t.number == number), None)
        if found is None:
            raise Unsupported(f"dataset {self.name} has no ticket {number}")
        return found

    def for_agent(self, agent: str) -> list[DatasetTicket]:
        return [t for t in self.tickets if agent in t.agents]

    def records(self, collection: str) -> Any:
        """A collection's records (loaded once, like the tickets: restart after rebuilding a dataset)."""
        if collection not in self._records:
            path = self._path / "records" / f"{collection}.json"
            self._records[collection] = json.loads(path.read_text()) if path.exists() else []
        return self._records[collection]

    def collections(self) -> list[str]:
        return sorted(p.stem for p in (self._path / "records").glob("*.json"))


def find_datasets(toolset: Toolset) -> dict[str, Path]:
    """The toolset's datasets by name: its own, then ./datasets (which may add or replace one)."""
    found: dict[str, Path] = {}
    for root in (toolset.datasets_dir, Path.cwd() / "datasets"):
        for meta in sorted(root.glob("*/dataset.json")) if root else []:
            if json.loads(meta.read_text()).get("toolset") == toolset.name:
                found[meta.parent.name] = meta.parent
    return found


@cache
def _load(path: Path) -> Dataset:
    dataset = Dataset.model_validate(
        {**json.loads((path / "dataset.json").read_text()), "tickets": json.loads((path / "tickets.json").read_text())}
    )
    dataset._path = path
    return dataset


def load_dataset(toolset: Toolset, name: str) -> Dataset:
    found = find_datasets(toolset)
    if name not in found:
        raise Unsupported(f"toolset {toolset.name} has no dataset {name!r}; it has: {', '.join(found) or 'none'}")
    return _load(found[name])


def _methods(protocol: type) -> list[str]:
    """A system Protocol's public methods, its bases' included."""
    seen: dict[str, None] = {}
    for cls in protocol.__mro__:
        if cls in (object, Protocol) or cls.__module__ == "typing":
            continue
        seen |= {m: None for m, v in vars(cls).items() if callable(v) and not m.startswith("_")}
    return list(seen)


class Systems:
    """One object over a backend per system: each method goes to the system whose Protocol declares it, so tools
    call `deps.data.<method>()` whichever backend serves that system."""

    def __init__(self, systems: dict[str, type], impls: dict[str, Any]) -> None:
        route: dict[str, Any] = {}
        owner: dict[str, str] = {}
        for name, protocol in systems.items():
            impl = impls[name]
            for method in _methods(protocol):
                if method in owner:
                    raise TypeError(f"systems {owner[method]} and {name} both declare {method}()")
                if not callable(getattr(impl, method, None)):
                    raise TypeError(f"system {name}: {type(impl).__name__} has no {method}()")
                route[method], owner[method] = getattr(impl, method), name
        self.__dict__["_route"] = route

    def __getattr__(self, name: str) -> Any:
        try:
            return self.__dict__["_route"][name]
        except KeyError:
            raise AttributeError(name) from None


def open_data(toolset: Toolset, dataset: Dataset, choice: dict[str, str] | None = None) -> Systems:
    """The turn's data: each system from its chosen backend (default `fixtures`), each backend built once."""
    built: dict[str, Any] = {}
    impls = {}
    for system in toolset.systems:
        backend = (choice or {}).get(system, "fixtures")
        if backend not in toolset.backends:
            raise Unsupported(f"toolset {toolset.name} has no {backend!r} backend for {system}")
        if backend not in built:
            built[backend] = toolset.backends[backend](dataset)
        impls[system] = built[backend]
    return Systems(toolset.systems, impls)
