"""Context redaction by spaCy NER, in the agent's own process: no API keys, no network.

Needs the `ner` extra (`pip install 'entrove-sdk[ner]'`) and a spaCy model, which is a wheel from spaCy's GitHub
releases rather than PyPI. By default only person names are masked, as `[name]`, the placeholder agent-forge writes.
"""

from __future__ import annotations

import asyncio
import re
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Self

from ._redactor import RedactionUnavailable

if TYPE_CHECKING:
    from spacy.language import Language
    from spacy.tokens import Span

# PERSON in the English models, PER in the multilingual one.
DEFAULT_LABELS: Mapping[str, str] = {"PERSON": "name", "PER": "name"}

# Any placeholder, ours or one already in the text: an entity that overlaps one is left alone.
_PLACEHOLDER = re.compile(r"\[[a-z_]+\]")
_PLACEHOLDER_WORD = re.compile(r"[a-z_]+")
# Components that may set or feed `doc.ents`; every other one is disabled for speed.
_NER_FACTORIES = {"ner", "entity_ruler", "span_ruler", "tok2vec", "transformer", "curated_transformer", "beam_ner"}
_MODELS_URL = "https://github.com/explosion/spacy-models/releases"


def _install_hint(model: str) -> str:
    return (
        f"Install it with `python -m spacy download {model}`, or install its wheel from {_MODELS_URL} "
        f"(e.g. '{model} @ {_MODELS_URL}/download/{model}-3.8.0/{model}-3.8.0-py3-none-any.whl')"
    )


class _SpacyNer:
    def __init__(self, model: str | Path | Language, *, labels: Mapping[str, str] | None = None) -> None:
        try:
            import spacy  # noqa: F401
        except ImportError as err:
            raise ImportError(
                f"{type(self).__name__} needs spaCy: pip install 'entrove-sdk[ner]', then a model (see the README)"
            ) from err
        labels = dict(DEFAULT_LABELS if labels is None else labels)
        for placeholder in labels.values():
            if not _PLACEHOLDER_WORD.fullmatch(placeholder):
                raise ValueError(f"labels must map to placeholder words such as 'name', got {placeholder!r}")
        self.labels = labels
        self.model = model
        self._name: str | Path | None = model if isinstance(model, str | Path) else None
        self._nlp: Language | None = None if isinstance(model, str | Path) else model
        self._lock = threading.Lock()
        runs = "|".join(re.escape(p) for p in sorted(set(labels.values())))
        self._runs = re.compile(rf"\[({runs})\](?:[ \t]+\[\1\])+") if runs else None

    def _language(self) -> Language:
        with self._lock:
            if self._nlp is None:
                import spacy

                assert self._name is not None
                name = str(self._name)
                try:
                    self._nlp = spacy.load(self._name)
                except Exception as err:
                    raise RedactionUnavailable(
                        f"spaCy model {name!r} could not be loaded ({type(err).__name__}). {_install_hint(name)}"
                    ) from None
            return self._nlp

    def load(self) -> Self:
        """Load the model now rather than on the first call; does nothing once loaded.

        Raises `RedactionUnavailable`, naming the model and how to install it, if the model is missing or won't load.
        Call it at startup to fail fast.
        """
        self._language()
        return self

    def _mask(self, texts: list[str]) -> list[str]:
        nlp = self._language()
        disable = [name for name in nlp.pipe_names if nlp.get_pipe_meta(name).factory not in _NER_FACTORIES]
        with self._lock:
            docs = list(nlp.pipe(texts, disable=disable))
        return [self._masked(text, doc.ents) for text, doc in zip(texts, docs, strict=True)]

    def _masked(self, text: str, ents: Sequence[Span]) -> str:
        placeholders = [m.span() for m in _PLACEHOLDER.finditer(text)]
        spans = [
            (ent.start_char, ent.end_char, self.labels[ent.label_])
            for ent in ents
            if ent.label_ in self.labels
            and not any(ent.start_char < end and start < ent.end_char for start, end in placeholders)
        ]
        # Right to left, so the offsets still to replace stay valid.
        for start, end, placeholder in sorted(spans, reverse=True):
            text = text[:start] + f"[{placeholder}]" + text[end:]
        return self._runs.sub(r"[\1]", text) if self._runs else text


class SpacyRedactor(_SpacyNer):
    """A `Redactor` that masks named entities with a spaCy model, in batches; see `RedactingEntrove`.

    `model` is a model's package name or path, passed to `spacy.load` on first use, or a loaded `Language`. `labels`
    maps entity labels to placeholders: by default person names (`PERSON`, `PER`) become `[name]`. Placeholders in
    the text are kept as they are, and a run of the same placeholder becomes one. If the model can't be loaded,
    calls raise `RedactionUnavailable`. Raises `ImportError` at once if spaCy isn't installed (the `ner` extra).
    """

    def __call__(self, texts: list[str]) -> list[str]:
        return self._mask(texts)


class AsyncSpacyRedactor(_SpacyNer):
    """An `AsyncRedactor` for `AsyncRedactingEntrove`: `SpacyRedactor`, run in a worker thread so the loop never blocks.

    `load()` is synchronous: call it at startup, before the loop serves requests.
    """

    async def __call__(self, texts: list[str]) -> list[str]:
        return await asyncio.to_thread(self._mask, texts)
