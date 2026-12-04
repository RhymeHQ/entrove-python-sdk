"""The passes a spec's `regions` add, and where `_pii` runs them.

- `early`, after emails, URLs and IBANs but before the card and phone rules, which would otherwise take a Luhn-valid
  stretch out of a longer number: digit-group runs and spaced French NIRs;
- `before_heuristics`: dates of birth after more keywords, then addresses, since `_heuristics`' address rules would
  otherwise take a street without its flat or town, or a date after "via DOB" for a street;
- `late`, after `_heuristics`: national phone numbers, bank details, usernames, links without a scheme;
- `last`, after the spec's own shapes: random-looking tokens (`_tokens`), and with `leftover_ids`, numbers still
  unmasked.

With regions, `_heuristics`' code passes also stop taking dates and amounts for codes.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from ._address import find_addresses
from ._heuristics import PASSES
from ._ids import (
    bank_numbers,
    card_runs,
    dates_of_birth,
    leftover_numbers,
    links,
    not_dates_or_amounts,
    old_dates,
    serial_runs,
    usernames,
)
from ._mask import fr_nir
from ._phones import phone_finder
from ._tokens import random_tokens

type Span = tuple[int, int]
type Pass = tuple[str, Callable[[str], list[Span]]]

_NIR = re.compile(r"(?<![\w-])[1-478] \d{2} \d{2} (?:\d{2}|2[AB]) \d{3} \d{3} \d{2}(?![\w-])", re.IGNORECASE)


def _nirs(text: str) -> list[Span]:
    return [m.span() for m in _NIR.finditer(text) if fr_nir(m[0])]


@dataclass(frozen=True)
class Structured:
    early: list[Pass]
    before_heuristics: list[Pass]
    heuristics: list[Pass]
    late: list[Pass]
    last: list[Pass]


def structured(regions: tuple[str, ...], leftover_ids: bool) -> Structured:
    return Structured(
        early=[("id", _nirs), ("card", card_runs), ("code", serial_runs)],
        before_heuristics=[("dob", dates_of_birth), ("dob", old_dates), ("address", find_addresses)],
        heuristics=[(kind, not_dates_or_amounts(find) if kind == "code" else find) for kind, find in PASSES],
        late=[
            ("phone", phone_finder(regions)),
            ("id", bank_numbers),
            ("id", usernames),
            ("url", links),
        ],
        last=[("code", random_tokens)] + ([("id", leftover_numbers)] if leftover_ids else []),
    )
