"""`uv run python -m evals.redaction`: score `entrove.redaction.redact_text` on synthetic tickets.

uv run python -m evals.redaction                       # dev, test and fresh, 300 tickets each, seed 0
uv run python -m evals.redaction --split test --n 1000 --show-leaks 20
uv run python -m evals.redaction --spec pii_shapes.json --json
"""

from __future__ import annotations

import argparse
import dataclasses
import inspect
import json
import sys
import time
from collections.abc import Callable

from .generate import Sample, check_templates, generate
from .score import Report, pick_leaks, score, show


def _redactor(spec: str | None, known: bool) -> Callable[[Sample], str]:
    from entrove.redaction import redact_text

    params = inspect.signature(redact_text).parameters
    for flag, name, wanted in (("--spec", "spec", spec is not None), ("--known", "known", known)):
        if wanted and name not in params:
            sys.exit(f"{flag}: this entrove.redaction.redact_text takes no `{name}` argument yet; run without {flag}.")
    kwargs: dict[str, object] = {"spec": spec} if spec is not None else {}

    def run(sample: Sample) -> str:
        extra = {**kwargs, "known": sample.known} if known else kwargs
        return redact_text(sample.text, **extra).text  # type: ignore[arg-type]

    return run


def _fmt(x: object) -> str:
    if x is None:
        return "  -  "
    if isinstance(x, float):
        return f"{x:5.3f}"
    return str(x)


def _table(title: str, rows: dict[str, dict[str, object]], cols: list[str]) -> str:
    width = max([len(title), *map(len, rows)]) + 2
    lines = [title.ljust(width) + "".join(c.rjust(19) for c in cols)]
    for name, row in rows.items():
        lines.append(name.ljust(width) + "".join(_fmt(row.get(c, "")).rjust(19) for c in cols))
    return "\n".join(lines)


_COLS = ["n", "span_recall", "char_recall", "leak_rate", "missed_rate", "kind_accuracy"]


def _print(split: str, report: Report, data: dict[str, object], seconds: float, details: bool) -> None:
    overall = data["overall"]
    assert isinstance(overall, dict)
    print(f"\n=== {split}: {report.samples} tickets, {seconds * 1000 / max(report.samples, 1):.2f} ms each ===")
    if report.align_errors:
        print(
            f"!! {len(report.align_errors)} tickets couldn't be aligned and weren't scored, e.g. {report.align_errors[0]}"
        )
    print(_table("kind", {**data["by_kind"], "OVERALL": overall}, _COLS))  # type: ignore[dict-item]
    if details:
        print()
        print(_table("kind/detail", data["by_detail"], _COLS))  # type: ignore[arg-type]
    print()
    if data["by_name_form"]:
        print(_table("name form", {**data["by_name_form"], **data["by_name_source"]}, _COLS))  # type: ignore[dict-item]
        print()
    print(_table("lang", data["by_lang"], ["n", "span_recall", "char_recall", "negative_survival"]))  # type: ignore[arg-type]
    print()
    print(_table("negative", data["negatives"], ["n", "survival"]))  # type: ignore[arg-type]
    print(
        f"\nprecision (masked chars inside gold spans): {_fmt(overall['precision'])}   "
        f"negative survival (not counting capitalised words): {_fmt(overall['negative_survival'])} "
        f"of {overall['negatives']}   "
        f"tickets leaking at least one value: {_fmt(overall['ticket_leak_rate'])}"
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="python -m evals.redaction", description="Score entrove.redaction on synthetic tickets."
    )
    parser.add_argument("--split", choices=["dev", "test", "fresh"], help="one template family; all three when omitted")
    parser.add_argument("--spec", help="a redaction spec (JSON or Markdown) passed to redact_text(text, spec=...)")
    parser.add_argument(
        "--known",
        action="store_true",
        help="pass each ticket's structured fields (requester name and email, cardholder, order id) as known=",
    )
    parser.add_argument("--n", type=int, default=300, help="tickets per split (default 300)")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--json", action="store_true", help="print the metrics as JSON")
    parser.add_argument("--show-leaks", type=int, default=0, metavar="K", help="print K leaked spans in context")
    parser.add_argument("--details", action="store_true", help="also break kinds down by detail (format, id type)")
    parser.add_argument("--dump", metavar="PATH", help="write the generated tickets and gold spans as JSONL")
    args = parser.parse_args(argv)

    check_templates()
    redact = _redactor(args.spec, args.known)
    results: dict[str, object] = {}
    dump = open(args.dump, "w", encoding="utf-8") if args.dump else None  # noqa: SIM115
    for split in [args.split] if args.split else ["dev", "test", "fresh"]:
        samples = generate(split, args.n, args.seed)
        if dump:
            for s in samples:
                dump.write(json.dumps(dataclasses.asdict(s), ensure_ascii=False) + "\n")
        started = time.perf_counter()
        outputs = [redact(s) for s in samples]
        seconds = time.perf_counter() - started
        report = score(samples, outputs)
        data = report.as_dict()
        results[split] = data
        if not args.json:
            _print(split, report, data, seconds, args.details)
            if args.show_leaks:
                print(f"\n--- {split}: leaks ({len(report.leaks)} in all) ---")
                for leak in pick_leaks(report.leaks, args.show_leaks):
                    print(show(leak))
    if dump:
        dump.close()
    if args.json:
        print(
            json.dumps(
                {"seed": args.seed, "n": args.n, "spec": args.spec, "known": args.known, "splits": results}, indent=2
            )
        )


if __name__ == "__main__":
    main()
