"""`SpacyRedactor`: local spaCy NER for names, with blank pipelines and entity rulers so no model is downloaded."""

from __future__ import annotations

import builtins
from typing import Any

import pytest
import spacy
from spacy.language import Language

from entrove.redaction import RedactionUnavailable, SpacyRedactor


def ruler(*patterns: tuple[str, str], lang: str = "en") -> Language:
    """A blank pipeline whose entity ruler tags each (label, phrase), standing in for a trained NER model."""
    nlp = spacy.blank(lang)
    nlp.add_pipe("entity_ruler").add_patterns([{"label": label, "pattern": phrase} for label, phrase in patterns])  # type: ignore[attr-defined]
    return nlp


NAMES = ruler(("PERSON", "Jane Doe"), ("PERSON", "Doe"), ("GPE", "Paris"), ("ORG", "Acme"), ("LOC", "Rivoli"))


# --- masking --------------------------------------------------------------------------------------------------------


# The ruler tags "name] Doe" and "email" across placeholders: neither may break one.
ACROSS_PLACEHOLDERS = ruler(("PERSON", [{"TEXT": "name"}, {"TEXT": "]"}, {"TEXT": "Doe"}]), ("PERSON", "email"))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("nlp", "labels", "texts", "expected"),
    [
        (
            NAMES,
            None,
            ["Hi Jane Doe, your Acme order ships from Paris", "nothing here", ""],
            ["Hi [name], your Acme order ships from Paris", "nothing here", ""],
        ),
        (
            ruler(("PER", "Marie Curie"), ("LOC", "Paris"), lang="xx"),
            None,
            ["Bonjour Marie Curie, à Paris"],
            ["Bonjour [name], à Paris"],
        ),
        (
            NAMES,
            {"PERSON": "name", "LOC": "address", "ORG": "org"},
            ["Jane Doe at Rivoli, for Acme in Paris"],
            ["[name] at [address], for [org] in Paris"],
        ),
        (
            ACROSS_PLACEHOLDERS,
            None,
            ["Hi [name] Doe, write to [email] or email us"],
            ["Hi [name] Doe, write to [email] or [name] us"],
        ),
        (
            ruler(("PERSON", "Jane"), ("PERSON", "Doe"), ("PERSON", "Smith")),
            None,
            ["Jane Doe Smith and [name] Jane wrote", "Jane\nDoe"],
            ["[name] and [name] wrote", "[name]\n[name]"],
        ),
        (
            NAMES,
            None,
            [f"{i}: Jane Doe met Doe and Jane Doe" for i in range(50)],
            [f"{i}: [name] met [name] and [name]" for i in range(50)],
        ),
    ],
    ids=["names-only", "PER", "labels-opt-in", "placeholders-kept", "runs-collapse", "order-and-offsets"],
)
def test_masks(nlp, labels, texts, expected):
    assert SpacyRedactor(nlp, labels=labels)(texts) == expected


@pytest.mark.parametrize("labels", [{"PERSON": "Name"}, {"PERSON": "[name]"}, {"PERSON": ""}], ids=str)
def test_labels_must_be_placeholder_words(labels):
    with pytest.raises(ValueError, match="placeholder"):
        SpacyRedactor(NAMES, labels=labels)


def test_one_pipe_call_per_batch_with_other_components_disabled():
    nlp = ruler(("PERSON", "Jane Doe"))

    @Language.component("explode")
    def explode(doc: Any) -> Any:
        raise AssertionError("a component NER doesn't need ran")

    nlp.add_pipe("explode")
    calls: list[dict[str, Any]] = []
    pipe = nlp.pipe

    def spy(texts: Any, **kwargs: Any) -> Any:
        texts = list(texts)
        calls.append({"texts": texts, **kwargs})
        return pipe(texts, **kwargs)

    nlp.pipe = spy  # type: ignore[method-assign]
    nlp_call = nlp.__class__.__call__
    nlp.__class__.__call__ = lambda *a, **k: pytest.fail("nlp() called per text")  # type: ignore[method-assign]
    try:
        assert SpacyRedactor(nlp)(["Jane Doe", "Jane Doe!"]) == ["[name]", "[name]!"]
    finally:
        nlp.__class__.__call__ = nlp_call  # type: ignore[method-assign]

    assert len(calls) == 1 and calls[0]["texts"] == ["Jane Doe", "Jane Doe!"]
    assert calls[0]["disable"] == ["explode"]


# --- loading ----------------------------------------------------------------------------------------------------------


def test_loads_a_model_by_name_lazily_and_once(monkeypatch):
    loads: list[str] = []

    def load(name: str, **kwargs: Any) -> Language:
        loads.append(name)
        return NAMES

    monkeypatch.setattr(spacy, "load", load)
    redactor = SpacyRedactor("en_core_web_sm")
    assert loads == []

    assert redactor(["Jane Doe"]) == ["[name]"]
    assert redactor(["Doe"]) == ["[name]"]
    assert redactor.load() is redactor
    assert loads == ["en_core_web_sm"]


def test_load_now_is_idempotent_and_fails_with_how_to_install(monkeypatch):
    def load(name: str, **kwargs: Any) -> Language:
        raise OSError(f"[E050] Can't find model '{name}'.")

    monkeypatch.setattr(spacy, "load", load)
    redactor = SpacyRedactor("xx_ent_wiki_sm")

    with pytest.raises(RedactionUnavailable) as caught:
        redactor.load()

    message = str(caught.value)
    assert "xx_ent_wiki_sm" in message and "python -m spacy download xx_ent_wiki_sm" in message
    assert "https://github.com/explosion/spacy-models/releases" in message
    # A failed load isn't kept: the next call tries again, and its error never holds the texts.
    with pytest.raises(RedactionUnavailable) as again:
        redactor(["Jane Doe"])
    assert "Jane" not in str(again.value)


def test_without_spacy_construction_names_the_extra(monkeypatch):
    real_import = builtins.__import__

    def no_spacy(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "spacy" or name.startswith("spacy."):
            raise ModuleNotFoundError("No module named 'spacy'", name="spacy")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_spacy)

    with pytest.raises(ImportError, match=r"entrove-sdk\[ner\]"):
        SpacyRedactor("xx_ent_wiki_sm")


# --- a real model -----------------------------------------------------------------------------------------------------


@pytest.mark.skipif(not spacy.util.is_package("xx_ent_wiki_sm"), reason="xx_ent_wiki_sm isn't installed")
def test_the_recommended_model_masks_names():
    redactor = SpacyRedactor("xx_ent_wiki_sm").load()

    assert redactor(
        [
            "Hi Jane Doe, your order 4821 shipped.",
            "Bonjour Marie Curie, votre commande est partie.",
            "Hi [name], your [email] is verified.",
        ]
    ) == [
        "Hi [name], your order 4821 shipped.",
        "Bonjour [name], votre commande est partie.",
        "Hi [name], your [email] is verified.",
    ]
