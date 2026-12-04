"""Generated coverage: values drawn from every shape of the example spec and the generic layer, as written and with
masks inferred from its examples alone, are masked whole in many contexts; known values in their variants are too; mask
inference itself; and how a built-in rule and a spec shape that overlap combine."""

from __future__ import annotations

import json
import random
import re
import time
import unicodedata
from collections.abc import Callable
from pathlib import Path

import pytest

from entrove.redaction import RedactionSpec, RedactionSpecError, redact_text
from entrove.redaction._infer import sample

EXAMPLES = Path(__file__).parents[2] / "examples/redaction"
DATA = json.loads((EXAMPLES / "agentic_cs.json").read_text())
SPEC = RedactionSpec.from_dict(DATA)


def _inferable(shape: dict) -> bool:
    try:
        RedactionSpec.from_dict({"version": 1, "shapes": [shape]})
    except RedactionSpecError:
        return False
    return True


# The same spec with each mask shape's mask and validator left to inference, where its examples allow one (single CPR
# and PESEL examples, and examples that differ in a dash, are refused).
_STRIPPED = [
    {k: v for k, v in s.items() if k not in ("mask", "validate")} if "mask" in s else s for s in DATA["shapes"]
]
INFERRED = RedactionSpec.from_dict(DATA | {"shapes": [s for s in _STRIPPED if _inferable(s)]})

_FULL_WIDTH = str.maketrans(
    {c: chr(ord(c) + 0xFEE0) for c in "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"}
)
CONTEXTS = [
    "{v}",
    "My number is {v}.",
    "({v})",
    "[{v}]",
    '"{v}"',
    "'{v}',",
    "«{v}»",
    "line one\n{v}\nline two",
    "a;{v}!",
    "ref={v}&lang=da",
    '{{"ref": "{v}"}}',
    "<td>{v}</td>",
    "https://help.example.com/t?ref={v}",
    "jane@example.com {v} +44 20 7946 0958",
    "Kortnummer: {v}, kontakt 0170 1234567",
    "4111111111111111/{v}, 0170 1234567",
    "Name: Jane Doe,\t{v}…\r\n",
    "№{v}：",
]
_ZW = "​"


def _variants(value: str) -> list[str]:
    """The value as drawn, in full-width characters, and with a zero-width space between its characters."""
    return [value, value.translate(_FULL_WIDTH), _ZW.join(value)]


def _seen(text: str) -> str:
    """`text` as a reader sees it: normalised, zero-width characters gone, placeholders blanked."""
    return re.sub(r"\[[a-z]+\]", " ", unicodedata.normalize("NFKC", text).replace(_ZW, ""))


def _leaks(spec: RedactionSpec, secret: str, context: str, inserted: str) -> list[str]:
    """The runs of three or more letters or digits of `secret` still seen once `context` holding it is redacted."""
    seen, around = _seen(redact_text(context.format(v=inserted), spec=spec).text), _seen(context.format(v=""))
    return [run for run in re.findall(r"[^\W_]{3,}", secret) if seen.count(run) > around.count(run)]


@pytest.mark.parametrize(
    ("spec", "shape"),
    # The spec's own shapes and the generic layer's (`_defaults`), which `describe()` leaves out; a reply shape's value
    # needs a question before it, which these contexts don't give (`test_spec` covers it).
    [(SPEC, dict(s.described)) for s in SPEC._shapes if "asked" not in s.described]
    + [(INFERRED, s) for s in INFERRED.describe() if s["inferred"]],
    ids=lambda p: p["name"] + ("-inferred" if p["inferred"] else "") if isinstance(p, dict) else "",
)
def test_every_shape_masks_generated_values_in_every_context(spec, shape):
    rng = random.Random(shape["name"])
    ignore_case = any(s.get("ignore_case") for s in DATA["shapes"] if s["name"] == shape["name"])
    misses = []
    for _ in range(10):
        if "mask" in shape:
            secret = sample(shape["mask"], rng, ignore_case=ignore_case, validate=shape["validate"])
            inserted = secret
        else:  # a keyword window: a keyword, then the value
            secret = sample(shape["value"], rng, validate=shape["validate"])
            inserted = f"{rng.choice(shape['after'])} {secret}"
        for context in CONTEXTS:
            for variant in _variants(inserted):
                if leaks := _leaks(spec, secret, context, variant):
                    misses.append((context, variant, leaks))

    assert not misses


NAMES = ["Søren Kjærgaard", "Zoë Brontë-Hale", "Mette Jørgensen", "Ngozi Adebayo", "Łukasz Wójcik", "Inès Lefèvre"]


@pytest.mark.parametrize("spec", [None, SPEC], ids=["no spec", "spec"])
def test_known_values_are_masked_in_every_variant_and_context(spec):
    misses = []
    for full in NAMES:
        first, last = full.split(" ")
        bare = "".join(c for c in unicodedata.normalize("NFD", full) if not unicodedata.combining(c))
        circled = "".join(chr(0x24D0 + ord(c) - 97) if "a" <= c <= "z" else c for c in bare.lower())  # "ⓢⓞⓡⓔⓝ …"
        # A symbol that folds to letters ("™" to "TM") inside an email address leaves it whole.
        variants = [full, full.upper(), full.lower(), bare, circled, first, last, f"{first}'s", f"{last}™@example.org"]
        known = {"name": [full], "email": [f"{first}.x@example.org"], "id": ["E-01KY4F1WQNJ1WAAZMJFSS56NJ6"]}
        for context in CONTEXTS:
            for variant in variants + [f"{first}.x@example.org", "e-01ky4f1wqnj1waazmjfss56nj6"]:
                seen = _seen(redact_text(context.format(v=variant), spec=spec, known=known).text).casefold()
                plain = unicodedata.normalize("NFKC", variant).casefold().removesuffix("'s").removesuffix("’s")
                parts = re.findall(r"[^\W\d_]{3,}", plain)
                if leaked := [p for p in parts if p != "example" and p in seen]:
                    misses.append((context, variant, leaked))

    assert not misses


@pytest.mark.parametrize(
    ("examples", "ignore_case", "expected"),
    [
        # Separators and repeated prefixes stay; the rest becomes classes with the lengths seen; a closed set of letters.
        (["RE-4012", "re-77731"], True, "re-{9:4-5}"),
        (["AB12/x9", "AB34/q7", "AB56/z1"], False, "AB{9:2}/{a:1}{9:1}"),
        (["E-01KY4F", "O-01KVBJ", "E-9ZZ4AA"], False, "[EO]-{X:6}"),
        # A validator all examples pass, if passing by chance is under 0.2%: two Luhn passes aren't enough.
        (["010190-1234", "311299-0007"], False, "{9:6}-{9:4} dk_cpr"),
        (["4111111111111111", "5500000000000004"], False, "{9:16}"),
        # Too broad, or not inferable: an explicit mask or more examples are asked for. A separator alone anchors
        # nothing; a run of separators or a long run does.
        (["48213377"], False, "numbers of fewer than 12 digits"),
        (["12.34", "56.78"], False, "amounts, dates"),
        (["Xk2pQ9wLm4", "Zz9Qa1Bb2c"], False, "ordinary words"),
        (["Jane Doe", "John Smith"], False, "ordinary words"),
        (["Room 1234"], False, "a word and a number"),
        (["sp.example.com/-/Xk2pQ9wLm4"], False, "{a:2}.{a:7}.{a:3}/-/{x:10}"),
        (["198112180008", "19811218-0008"], False, "differ in their separators"),
        (["AB-1", "AB-2"], False, "fewer than 4 characters"),
    ],
)
def test_mask_inference(examples, ignore_case, expected):
    shape = {"name": "s", "kind": "id", "examples": examples, "ignore_case": ignore_case}
    try:
        (described,) = RedactionSpec.from_dict({"version": 1, "shapes": [shape]}).describe()
    except RedactionSpecError as e:
        assert expected in str(e) and "(inferred mask)" not in str(e)
        assert not any(example in str(e) for example in examples)
    else:
        assert described["inferred"]
        assert f"{described['mask']} {described['validate']}".removesuffix(" None") == expected


OVERLAP = RedactionSpec.from_dict(
    {
        "version": 1,
        "shapes": [
            {"name": "account", "kind": "id", "mask": "AC/{9:4} {9:3} {9:4}", "examples": ["AC/0123 456 7890"]},
            {"name": "voucher", "kind": "code", "mask": "{9:4}/{9:4}", "examples": ["1234/5678"]},
            {"name": "cpr", "kind": "id", "mask": "{9:6}-{9:4}", "validate": "dk_cpr", "examples": ["010190-1234"]},
            # A window whose value could match its own keyword still loads.
            {
                "name": "user",
                "kind": "id",
                "after": ["username"],
                "within_words": 2,
                "value": "{[A-Za-z0-9._-]:3-32}",
                "examples": ["username jane_doe85"],
            },
        ],
        "keep": [{"mask": "RE{9:4}", "examples": ["RE4012"]}],
    }
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # A built-in match and a spec shape that overlap are masked as their union, as the built-in's kind (alone, the
        # phone rule leaves "/9012" and "AC/")...
        ("+45 1234 5678/9012", "[phone]"),
        ("AC/0207 946 0958", "[phone]"),
        # ...unless a validated shape reaches past it (the card rule alone leaves "-1234"); one held whole inside an
        # email or a card keeps that kind.
        ("4111 1111 19 010190-1234", "[id]"),
        ("010190-1234@example.com 010190-1234", "[email] [id]"),
        ("010190-1234/5678", "[id]"),
        # Masks that a shape's match bridges, each whole already, stay as the passes made them; a kept value is never
        # part of a union.
        ("0207 946 0958/1234/5678", "[phone]/[code]"),
        ("0207 946 0958/4111 1111 1111 1111", "[phone]/[card]"),
        ("username jane_doe85", "username [id]"),
        ("RE4012 0207 946 0958/1234", "RE4012 [phone]"),
    ],
)
def test_overlapping_rules_mask_the_union(text, expected):
    assert redact_text(text, spec=OVERLAP).text == expected


def test_overlapping_shapes_take_linear_time():
    # Two shapes whose matches chain into one group over the whole text.
    spec = RedactionSpec.from_dict(
        {
            "version": 1,
            "shapes": [
                {"name": "a", "kind": "code", "mask": "{9:4}-{9:4}", "examples": ["7231-8642"]},
                {"name": "b", "kind": "code", "mask": "{9:4} {9:4}", "examples": ["7231 8642"]},
            ],
        }
    )

    def seconds(n: int) -> float:  # the best of three, so a pause doesn't count
        text = "7231-8642 " * n
        return min(_timed(lambda: redact_text(text, spec=spec)) for _ in range(3))

    assert seconds(4000) < 6 * max(seconds(1000), 0.005)


def _timed(call: Callable[[], object]) -> float:
    start = time.perf_counter()
    call()
    return time.perf_counter() - start
