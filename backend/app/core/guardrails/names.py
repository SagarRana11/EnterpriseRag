"""D-0209: person names in documents from a local ONNX token classifier. The small spaCy model used
before took capitalised headings ("Annex A. Contacts") for names and missed real ones."""

import hashlib
import json
import re
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterator, Sequence
from itertools import pairwise
from pathlib import Path
from typing import Any, Protocol

import numpy as np

NAME_MODEL = "Jean-Baptiste/roberta-large-ner-english"
NAME_MODEL_REVISION = "8f3abc1ef81ffbbb0e80568d4fed1dd10d459548"
NAME_MODEL_FILES = ["config.json", "vocab.json", "merges.txt", "model.onnx"]

WINDOW = 256
OVERLAP = 32
BATCH = 32
_BOS, _PAD, _EOS = 0, 1, 2  # RoBERTa special tokens

Span = tuple[int, int]
NAME_WORD = r"[^\W\d_]+(?:[.'’\-][^\W\d_]+)*\.?"
_WORD = re.compile(NAME_WORD)
# A sentence ends after a word of three letters or more, so "S. Rao" and "Dr. Rao" stay whole.
_SENTENCE_END = re.compile(r"(?<=[^\W\d_]{3}[.!?])\s+|\n+")
CACHE_SIZE = 50_000


class NameFinder(Protocol):
    def warm_up(self) -> None: ...

    def find(self, texts: Sequence[str]) -> list[list[Span]]:
        """Per text, the start and end of each person name."""
        ...


def may_hold_name(text: str) -> bool:
    """D-0138: a name is two or more capitalised words in a row; other text needs no model."""
    return any(
        a[0][0].isupper() and b[0][0].isupper() and text[a.end() : b.start()].isspace()
        for a, b in pairwise(_WORD.finditer(text))
    )


def sentences(text: str) -> list[Span]:
    cuts = [0, *(m.end() for m in _SENTENCE_END.finditer(text)), len(text)]
    return [(a, b) for a, b in pairwise(cuts) if a < b]


def spans_of_words(text: str, is_person: Callable[[int, int], bool]) -> list[Span]:
    """Joins neighbouring person words; punctuation other than a space ends a name."""
    spans: list[Span] = []
    for m in _WORD.finditer(text):
        if not is_person(m.start(), m.end()):
            continue
        # The full stop of an initial belongs to the name, the one ending a sentence does not.
        end = m.end() - 1 if m[0].endswith(".") and len(m[0]) > 4 else m.end()
        if spans and text[spans[-1][1] : m.start()].isspace():
            spans[-1] = (spans[-1][0], end)
        else:
            spans.append((m.start(), end))
    return [(a, b - 1) if text[a:b].endswith(".") and b - a > 4 else (a, b) for a, b in spans]


def windows(count: int) -> Iterator[tuple[int, int, int, int]]:
    """(start, end, first, last): the tokens a window reads, and those whose label it decides.
    Tokens near a cut are decided by the window that sees both sides of them."""
    start = 0
    while start < count:
        end = min(start + WINDOW, count)
        first = start + OVERLAP // 2 if start else 0
        yield start, end, first, end if end == count else end - OVERLAP // 2
        if end == count:
            return
        start = end - OVERLAP


def _digest(text: str) -> bytes:
    return hashlib.sha256(text.encode()).digest()


class OnnxNameFinder:
    """Weights come from the Hugging Face cache (baked into the image, NFR-GRD-04). The model is
    slow on a CPU, so it reads only sentences that can hold a name, and each one once: prompts
    repeat the same chunks."""

    def __init__(self) -> None:
        self._loaded: tuple[Any, Any, int] | None = None
        self._lock = threading.Lock()
        # Digests as keys: no document text is kept in memory (NFR-ING-04).
        self._seen: OrderedDict[bytes, list[Span]] = OrderedDict()
        self._seen_lock = threading.Lock()

    def _get(self) -> tuple[Any, Any, int]:
        with self._lock:
            if self._loaded is None:
                import onnxruntime as ort  # type: ignore[import-untyped]
                from huggingface_hub import snapshot_download
                from tokenizers import ByteLevelBPETokenizer

                path = Path(
                    snapshot_download(
                        NAME_MODEL, revision=NAME_MODEL_REVISION, allow_patterns=NAME_MODEL_FILES
                    )
                )
                labels = json.loads((path / "config.json").read_text())["id2label"]
                person = next(int(i) for i, label in labels.items() if label == "PER")
                tokenizer = ByteLevelBPETokenizer(
                    str(path / "vocab.json"), str(path / "merges.txt"), add_prefix_space=True
                )
                options = ort.SessionOptions()
                # Without the arena, memory of a large batch goes back after the run.
                options.enable_cpu_mem_arena = False
                session = ort.InferenceSession(
                    str(path / "model.onnx"), options, providers=["CPUExecutionProvider"]
                )
                self._loaded = (tokenizer, session, person)
            return self._loaded

    def warm_up(self) -> None:
        self._get()

    def find(self, texts: Sequence[str]) -> list[list[Span]]:
        cut = [[(a, t[a:b]) for a, b in sentences(t) if may_hold_name(t[a:b])] for t in texts]
        known: dict[str, list[Span]] = {}
        new: list[str] = []
        with self._seen_lock:
            for part in dict.fromkeys(p for parts in cut for _, p in parts):
                key = _digest(part)
                if key in self._seen:
                    self._seen.move_to_end(key)
                    known[part] = self._seen[key]
                else:
                    new.append(part)
        known.update(zip(new, self._run(new), strict=True))
        with self._seen_lock:
            self._seen.update((_digest(p), known[p]) for p in new)
            while len(self._seen) > CACHE_SIZE:
                self._seen.popitem(last=False)
        return [[(at + a, at + b) for at, p in parts for a, b in known[p]] for parts in cut]

    def _run(self, texts: Sequence[str]) -> list[list[Span]]:
        if not texts:
            return []
        tokenizer, session, person = self._get()
        encoded = [tokenizer.encode(t) for t in texts]
        jobs = [(i, *w) for i, e in enumerate(encoded) for w in windows(len(e.ids))]
        # Similar lengths together, so short texts are not padded to the longest one.
        jobs.sort(key=lambda j: j[2] - j[1])
        # Per text, the characters that person tokens cover.
        covered = [bytearray(len(t)) for t in texts]
        for at in range(0, len(jobs), BATCH):
            batch = jobs[at : at + BATCH]
            width = max(end - start for _, start, end, _, _ in batch) + 2
            ids = np.full((len(batch), width), _PAD, dtype=np.int64)
            mask = np.zeros((len(batch), width), dtype=np.int64)
            for row, (i, start, end, _, _) in enumerate(batch):
                size = end - start + 2
                ids[row, :size] = [_BOS, *encoded[i].ids[start:end], _EOS]
                mask[row, :size] = 1
            logits = session.run(None, {"input_ids": ids, "attention_mask": mask})[0]
            found = logits.argmax(axis=2) == person
            for row, (i, start, _, first, last) in enumerate(batch):
                for token in range(first, last):
                    if found[row, token - start + 1]:
                        a, b = encoded[i].offsets[token]
                        covered[i][a:b] = b"\x01" * (b - a)
        # The first character decides for the word, as the model was trained on first tokens.
        return [
            spans_of_words(t, lambda start, _, c=c: bool(c[start]))  # type: ignore[misc]
            for t, c in zip(texts, covered, strict=True)
        ]
