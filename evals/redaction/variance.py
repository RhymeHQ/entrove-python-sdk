"""`uv run python -m evals.redaction.variance`: how much the eval's numbers move with the seed and the tickets drawn.

For each split and spec setting it reports, per metric, the value at the first seed, the range over several seeds,
and a 95% interval from a bootstrap over whole tickets at that seed (tickets are resampled, not spans, since the spans
of one ticket share its template and values). Both measure variation within a template family only: they say nothing
about how the redactor does on wording no template has, which is what the held-out families are for. Prints
aggregates only, never ticket text.
"""

from __future__ import annotations

import argparse
import json
import random

from entrove.redaction import RedactionSpec, redact_text

from .generate import Sample, generate
from .score import score

_OVERALL = ["span_recall", "precision", "negative_survival", "ticket_leak_rate"]


def _metrics(samples: list[Sample], outputs: list[str], kinds: list[str]) -> dict[str, float | None]:
    data = score(samples, outputs).as_dict()
    overall, by_kind = data["overall"], data["by_kind"]
    assert isinstance(overall, dict) and isinstance(by_kind, dict)
    return {**{m: overall[m] for m in _OVERALL}, **{k: by_kind.get(k, {}).get("span_recall") for k in kinds}}


def _quantile(values: list[float], q: float) -> float:
    return sorted(values)[min(len(values) - 1, int(q * len(values)))]


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m evals.redaction.variance")
    parser.add_argument("--split", choices=["dev", "test", "fresh"], action="append")
    parser.add_argument("--spec", help="also score with this spec")
    parser.add_argument("--n", type=int, default=1000)
    parser.add_argument("--seeds", type=int, default=5, help="seeds 0 .. N-1")
    parser.add_argument("--boot", type=int, default=1000, help="bootstrap resamples at the first seed")
    parser.add_argument("--kind", action="append", default=[], help="a kind to report span recall for")
    args = parser.parse_args(argv)
    specs = {"no spec": None, **({"spec": RedactionSpec.load(args.spec)} if args.spec else {})}
    result: dict[str, dict[str, dict[str, object]]] = {}
    for split in args.split or ["test", "fresh"]:
        for label, spec in specs.items():
            per_seed, first = [], None
            for seed in range(args.seeds):
                samples = generate(split, args.n, seed)
                outputs = [redact_text(s.text, spec=spec, known=s.known).text for s in samples]
                per_seed.append(_metrics(samples, outputs, args.kind))
                first = first or (samples, outputs)
            assert first is not None
            samples, outputs = first
            rng = random.Random(0)
            boots = []
            for _ in range(args.boot):
                picks = [rng.randrange(len(samples)) for _ in samples]
                boots.append(_metrics([samples[i] for i in picks], [outputs[i] for i in picks], args.kind))
            rows: dict[str, object] = {}
            for metric in per_seed[0]:
                seen = [m[metric] for m in per_seed if m[metric] is not None]
                drawn = [b[metric] for b in boots if b[metric] is not None]
                if seen and drawn:
                    rows[metric] = {
                        "seed0": per_seed[0][metric],
                        "seed_range": [min(seen), max(seen)],
                        "ci95": [_quantile(drawn, 0.025), _quantile(drawn, 0.975)],
                    }
            result[f"{split} / {label}"] = rows
            print(f"\n=== {split} / {label} ({args.n} tickets, seeds 0-{args.seeds - 1}) ===")
            for metric, row in rows.items():
                assert isinstance(row, dict)
                lo, hi = row["seed_range"]
                clo, chi = row["ci95"]
                print(f"{metric:20} {row['seed0']:.3f}   seeds {lo:.3f}-{hi:.3f}   95% CI {clo:.3f}-{chi:.3f}")
    print("\n" + json.dumps(result))


if __name__ == "__main__":
    main()
