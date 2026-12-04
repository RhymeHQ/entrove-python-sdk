"""Score a redactor's output against gold spans: recall, leaks, kind accuracy, precision and negative survival.

The redactor returns text with `[kind]` placeholders and leaves everything else as given, so the output is aligned
back to the input: each literal stretch between placeholders is found in the input in order, and what lies between is
what a placeholder replaced. Whitespace is never counted, so "Anna Larsen" masked as "[name] [name]" counts as
fully masked. Each literal stretch is taken at its leftmost match, so if the same text also occurs inside the masked
stretch before it, the split lands early: with whitespace between two placeholders that only moves kind credit, but a
non-space literal such as ", " found too early would count a masked character as kept. Checked against the
redactor's own masks on these templates, it doesn't happen in practice.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field

from .generate import ACCEPTED, Sample, Span

_CAPITALISED = "capitalised_word"
_PLACEHOLDER = re.compile(r"\[([a-z][a-z0-9_]{0,31})\]")


class AlignError(ValueError):
    pass


def align(given: str, redacted: str) -> list[str | None]:
    """For each character of `given`, the kind of the placeholder that replaced it, or None if it was kept."""
    parts = _PLACEHOLDER.split(redacted)
    literals, kinds = parts[0::2], parts[1::2]
    if not given.startswith(literals[0]):
        raise AlignError("redacted text doesn't start like the input")
    if not kinds:
        if redacted != given:
            raise AlignError("redacted text differs from the input but has no placeholders")
        return [None] * len(given)
    mask: list[str | None] = [None] * len(given)
    pos = len(literals[0])
    for i, kind in enumerate(kinds):
        literal = literals[i + 1]
        if i == len(kinds) - 1:
            at = len(given) - len(literal)
            if not given.endswith(literal) or at <= pos:
                raise AlignError("redacted text doesn't end like the input")
        else:
            at = given.find(literal, pos + 1) if literal else pos + 1
            if at < 0:
                raise AlignError(f"can't find {literal!r} in the input after position {pos}")
        mask[pos:at] = [kind] * (at - pos)
        pos = at + len(literal)
    return mask


@dataclass
class _Tally:
    spans: int = 0
    full: int = 0
    missed: int = 0  # not one character masked
    chars: int = 0
    masked_chars: int = 0
    touched: int = 0  # at least one character masked
    right_kind: int = 0

    def add(self, total: int, masked: int, right_kind: bool | None) -> None:
        self.spans += 1
        self.chars += total
        self.masked_chars += masked
        self.full += masked == total
        self.missed += masked == 0
        if right_kind is not None:
            self.touched += 1
            self.right_kind += right_kind

    def row(self) -> dict[str, float | int | None]:
        def ratio(a: int, b: int) -> float | None:
            return round(a / b, 4) if b else None

        return {
            "n": self.spans,
            "span_recall": ratio(self.full, self.spans),
            "char_recall": ratio(self.masked_chars, self.chars),
            "leak_rate": ratio(self.spans - self.full, self.spans),
            "missed_rate": ratio(self.missed, self.spans),
            "kind_accuracy": ratio(self.right_kind, self.touched),
        }


@dataclass
class Leak:
    sample: Sample
    span: Span
    mask: list[str | None]


@dataclass
class Report:
    by_kind: dict[str, _Tally] = field(default_factory=lambda: defaultdict(_Tally))
    by_detail: dict[str, _Tally] = field(default_factory=lambda: defaultdict(_Tally))
    by_lang: dict[str, _Tally] = field(default_factory=lambda: defaultdict(_Tally))
    by_name_form: dict[str, _Tally] = field(default_factory=lambda: defaultdict(_Tally))
    by_name_source: dict[str, _Tally] = field(default_factory=lambda: defaultdict(_Tally))
    overall: _Tally = field(default_factory=_Tally)
    negatives: dict[str, list[int]] = field(default_factory=lambda: defaultdict(lambda: [0, 0]))  # [survived, n]
    negatives_by_lang: dict[str, list[int]] = field(default_factory=lambda: defaultdict(lambda: [0, 0]))
    masked_in_gold: int = 0
    masked_total: int = 0
    samples: int = 0
    leaky_samples: int = 0  # tickets with at least one gold span not fully masked
    align_errors: list[str] = field(default_factory=list)
    leaks: list[Leak] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        # Capitalised template words outnumber every other negative and nothing masks them, so they'd swamp the
        # headline; they keep their own row.
        counted = [pair for kind, pair in self.negatives.items() if kind != _CAPITALISED]
        survived, negatives = sum(s for s, _ in counted), sum(n for _, n in counted)
        return {
            "samples": self.samples,
            "align_errors": len(self.align_errors),
            "overall": {
                **self.overall.row(),
                # The share of scored tickets that leak at least one value: what a "no PII ever" rule is judged by.
                "ticket_leak_rate": round(self.leaky_samples / scored, 4)
                if (scored := self.samples - len(self.align_errors))
                else None,
                "precision": round(self.masked_in_gold / self.masked_total, 4) if self.masked_total else None,
                "negative_survival": _survival([survived, negatives]),
                "negatives": negatives,
            },
            "by_kind": {k: t.row() for k, t in sorted(self.by_kind.items())},
            "by_detail": {k: t.row() for k, t in sorted(self.by_detail.items())},
            "by_name_form": {k: t.row() for k, t in sorted(self.by_name_form.items())},
            "by_name_source": {k: t.row() for k, t in sorted(self.by_name_source.items())},
            "by_lang": {
                lang: {**t.row(), "negative_survival": _survival(self.negatives_by_lang[lang])}
                for lang, t in sorted(self.by_lang.items())
            },
            "negatives": {k: {"n": n, "survival": _survival([s, n])} for k, (s, n) in sorted(self.negatives.items())},
        }


def _survival(pair: list[int]) -> float | None:
    survived, n = pair
    return round(survived / n, 4) if n else None


def _name_source(span: Span) -> str:
    """Agents' names are never known fields and never unseen, so they get their own row rather than weigh on `seen`."""
    return "agent names" if span.detail == "agent" else "unseen names" if span.unseen else "seen names"


def _counted(text: str, span: Span) -> list[int]:
    return [i for i in range(span.start, span.end) if not text[i].isspace()]


def score(samples: Iterable[Sample], outputs: Iterable[str]) -> Report:
    report = Report()
    for sample, redacted in zip(samples, outputs, strict=True):
        report.samples += 1
        try:
            mask = align(sample.text, redacted)
        except AlignError as e:
            report.align_errors.append(f"{sample.id}: {e}")
            continue
        in_gold = set()
        leaky = False
        for span in sample.spans:
            idx = _counted(sample.text, span)
            in_gold.update(idx)
            kinds = [k for i in idx if (k := mask[i])]
            right = max(sorted(set(kinds)), key=kinds.count) in ACCEPTED[span.kind] if kinds else None
            for tally in (
                report.overall,
                report.by_kind[span.kind],
                report.by_lang[sample.lang],
                report.by_detail[f"{span.kind}/{span.detail}" if span.detail else span.kind],
                *([report.by_name_form[span.form]] if span.form else []),
                *(
                    [
                        report.by_name_source["in known fields" if span.in_known else "not in known fields"],
                        report.by_name_source[_name_source(span)],
                    ]
                    if span.kind == "name"
                    else []
                ),
            ):
                tally.add(len(idx), len(kinds), right)
            if len(kinds) < len(idx):
                report.leaks.append(Leak(sample, span, mask))
                leaky = True
        report.leaky_samples += leaky
        masked = {i for i, k in enumerate(mask) if k and not sample.text[i].isspace()}
        report.masked_total += len(masked)
        report.masked_in_gold += len(masked & in_gold)
        for neg in sample.negatives:
            survived = not any(mask[i] for i in range(neg.start, neg.end))
            pairs = [report.negatives[neg.kind]]
            if neg.kind != _CAPITALISED:
                pairs.append(report.negatives_by_lang[sample.lang])
            for pair in pairs:
                pair[0] += survived
                pair[1] += 1
    return report


def show(leak: Leak, width: int = 50) -> str:
    """A leaked span in its context, and what the redactor made of that stretch."""
    text, span, mask = leak.sample.text, leak.span, leak.mask
    lo, hi = max(0, span.start - width), min(len(text), span.end + width)

    def plain(a: int, b: int) -> str:
        return text[a:b].replace("\n", "⏎")

    def redacted(a: int, b: int) -> str:
        out, i = [], a
        while i < b:
            if kind := mask[i]:
                while i < b and mask[i] == kind:
                    i += 1
                out.append(f"[{kind}]")
            else:
                out.append(text[i].replace("\n", "⏎"))
                i += 1
        return "".join(out)

    detail = (f"/{span.detail}" if span.detail else "") + (f" ({span.form})" if span.form else "")
    return (
        f"{span.kind}{detail}  {leak.sample.id} ({leak.sample.lang})\n"
        f"  gold: …{plain(lo, span.start)}«{plain(span.start, span.end)}»{plain(span.end, hi)}…\n"
        f"  got:  …{redacted(lo, span.start)}«{redacted(span.start, span.end)}»{redacted(span.end, hi)}…"
    )


def pick_leaks(leaks: list[Leak], k: int) -> list[Leak]:
    """Up to `k` leaks, taken in turn from each kind, so a rare kind isn't drowned out by a common one."""
    by_kind: dict[str, list[Leak]] = defaultdict(list)
    for leak in leaks:
        by_kind[leak.span.kind].append(leak)
    picked: list[Leak] = []
    while len(picked) < k and any(by_kind.values()):
        for kind in sorted(by_kind):
            if by_kind[kind] and len(picked) < k:
                picked.append(by_kind[kind].pop(0))
    return picked
