"""`SpacyRedactor`: local spaCy NER for names, with blank pipelines and entity rulers so no model is downloaded."""

from __future__ import annotations

import asyncio
import builtins
import logging
import threading
from typing import Any

import pytest
import spacy
from conftest import batch_body, respond
from spacy.language import Language

from entrove.redaction import (
    AsyncRedactingEntrove,
    AsyncSpacyRedactor,
    RedactingEntrove,
    RedactionUnavailable,
    SpacyRedactor,
)

EMAIL = "jane.doe@example.com"
INTENTS = {"requestId": "req_s", "strategy": "search", "totalIntents": 0, "intents": []}


def ruler(*patterns: tuple[str, str], lang: str = "en") -> Language:
    """A blank pipeline whose entity ruler tags each (label, phrase), standing in for a trained NER model."""
    nlp = spacy.blank(lang)
    nlp.add_pipe("entity_ruler").add_patterns([{"label": label, "pattern": phrase} for label, phrase in patterns])  # type: ignore[attr-defined]
    return nlp


NAMES = ruler(("PERSON", "Jane Doe"), ("PERSON", "Doe"), ("GPE", "Paris"), ("ORG", "Acme"), ("LOC", "Rivoli"))


@pytest.fixture
def client_classes():
    return RedactingEntrove, AsyncRedactingEntrove


# --- masking --------------------------------------------------------------------------------------------------------


def test_masks_person_names_only_by_default():
    redactor = SpacyRedactor(NAMES)

    assert redactor(["Hi Jane Doe, your Acme order ships from Paris", "nothing here", ""]) == [
        "Hi [name], your Acme order ships from Paris",
        "nothing here",
        "",
    ]


def test_masks_per_from_multilingual_models():
    redactor = SpacyRedactor(ruler(("PER", "Marie Curie"), ("LOC", "Paris"), lang="xx"))

    assert redactor(["Bonjour Marie Curie, à Paris"]) == ["Bonjour [name], à Paris"]


def test_labels_opt_in_to_more_entities():
    redactor = SpacyRedactor(NAMES, labels={"PERSON": "name", "LOC": "address", "ORG": "org"})

    assert redactor(["Jane Doe at Rivoli, for Acme in Paris"]) == ["[name] at [address], for [org] in Paris"]


@pytest.mark.parametrize("labels", [{"PERSON": "Name"}, {"PERSON": "[name]"}, {"PERSON": ""}], ids=str)
def test_labels_must_be_placeholder_words(labels):
    with pytest.raises(ValueError, match="placeholder"):
        SpacyRedactor(NAMES, labels=labels)


def test_placeholders_pass_through_and_overlapping_entities_are_skipped():
    # The ruler tags "name] Doe" and "email" across placeholders: neither may break one.
    nlp = ruler(("PERSON", [{"TEXT": "name"}, {"TEXT": "]"}, {"TEXT": "Doe"}]), ("PERSON", "email"))  # type: ignore[arg-type]
    redactor = SpacyRedactor(nlp)

    assert redactor(["Hi [name] Doe, write to [email] or email us"]) == ["Hi [name] Doe, write to [email] or [name] us"]


def test_runs_of_names_collapse_into_one():
    redactor = SpacyRedactor(ruler(("PERSON", "Jane"), ("PERSON", "Doe"), ("PERSON", "Smith")))

    assert redactor(["Jane Doe Smith and [name] Jane wrote", "Jane\nDoe"]) == [
        "[name] and [name] wrote",
        "[name]\n[name]",
    ]


def test_keeps_order_and_length_and_replaces_right_to_left():
    redactor = SpacyRedactor(NAMES)
    texts = [f"{i}: Jane Doe met Doe and Jane Doe" for i in range(50)]

    assert redactor(texts) == [f"{i}: [name] met [name] and [name]" for i in range(50)]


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


def test_a_loaded_language_needs_no_load():
    redactor = SpacyRedactor(NAMES)

    assert redactor.load() is redactor.load() is redactor


def test_without_spacy_construction_names_the_extra(monkeypatch):
    real_import = builtins.__import__

    def no_spacy(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "spacy" or name.startswith("spacy."):
            raise ModuleNotFoundError("No module named 'spacy'", name="spacy")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_spacy)

    for cls in (SpacyRedactor, AsyncSpacyRedactor):
        with pytest.raises(ImportError, match=r"entrove-sdk\[ner\]"):
            cls("xx_ent_wiki_sm")


# --- async ------------------------------------------------------------------------------------------------------------


def test_async_runs_off_the_event_loop():
    nlp = ruler(("PERSON", "Jane Doe"))
    loop_thread = threading.get_ident()
    seen: dict[str, Any] = {}
    released = threading.Event()
    pipe = nlp.pipe

    def slow_pipe(texts: Any, **kwargs: Any) -> Any:
        seen["thread"] = threading.get_ident()
        # Blocks until a coroutine on the loop runs: it only can if this runs on another thread.
        seen["loop_ran"] = released.wait(timeout=5)
        return pipe(texts, **kwargs)

    nlp.pipe = slow_pipe  # type: ignore[method-assign]
    redactor = AsyncSpacyRedactor(nlp)

    async def main() -> list[str]:
        async def tick() -> None:
            await asyncio.sleep(0.01)
            released.set()

        masked, _ = await asyncio.gather(redactor(["Hi Jane Doe"]), tick())
        return masked

    assert asyncio.run(main()) == ["Hi [name]"]
    assert seen["loop_ran"] and seen["thread"] != loop_thread


def test_async_load_failure_is_unavailable(monkeypatch):
    monkeypatch.setattr(spacy, "load", lambda name, **kwargs: (_ for _ in ()).throw(OSError("E050")))
    redactor = AsyncSpacyRedactor("en_core_web_sm")

    with pytest.raises(RedactionUnavailable, match="en_core_web_sm"):
        asyncio.run(redactor(["Jane Doe"]))
    with pytest.raises(RedactionUnavailable):
        redactor.load()


# --- in the redacting clients -----------------------------------------------------------------------------------------


@pytest.fixture
def make(make_client, request):
    """`make_client` with a `SpacyRedactor` (sync) or `AsyncSpacyRedactor` (async) over `nlp`."""
    is_async = request.node.callspec.params["make_client"] == "async"

    def _make(model: Language | str, *responses: Any) -> tuple[Any, Any]:
        redactor = AsyncSpacyRedactor(model) if is_async else SpacyRedactor(model)
        return make_client(*responses, redactor=redactor)

    return _make


def test_client_runs_patterns_then_heuristics_then_ner(make):
    client, transport = make(NAMES, respond(200, batch_body("created")))

    client.post_activity(
        {
            "externalId": "a0",
            "status": "done",
            "requester": f"Jane Doe <{EMAIL}>",
            "output": "Sent to Jane Doe at 12 Rue de Rivoli, Paris",
            "metadata": {"by": "Doe"},
        }
    )

    sent = transport.body()["activities"][0]
    assert sent["requester"] == "[name] <[email]>"
    assert sent["output"] == "Sent to [name] at [address], Paris"
    assert sent["metadata"] == {"by": "[name]"}


def test_client_strips_free_text_when_the_model_is_missing(make, monkeypatch, caplog):
    monkeypatch.setattr(spacy, "load", lambda name, **kwargs: (_ for _ in ()).throw(OSError("E050")))
    client, transport = make("en_core_web_sm", respond(200, batch_body("created")))

    with caplog.at_level(logging.WARNING, logger="entrove.redaction"):
        client.post_activity({"externalId": "a0", "status": "done", "output": "Jane Doe", "summary": "Refund"})

    assert transport.body()["activities"][0] == {"externalId": "a0", "status": "done", "summary": "Refund"}
    assert "RedactionUnavailable" in caplog.text and "Jane" not in caplog.text


def test_client_search_intents_masks_or_raises(make, monkeypatch):
    client, transport = make(NAMES, respond(200, INTENTS))
    client.search_intents(f"Jane Doe can't log in from {EMAIL}")
    assert transport.body() == {"summary": "[name] can't log in from [email]"}

    monkeypatch.setattr(spacy, "load", lambda name, **kwargs: (_ for _ in ()).throw(OSError("E050")))
    client, transport = make("en_core_web_sm")
    with pytest.raises(RedactionUnavailable, match="en_core_web_sm"):
        client.search_intents("Jane Doe can't log in")
    assert transport.calls == []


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
