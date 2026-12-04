from __future__ import annotations

import re
import unicodedata
from collections import deque
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

from imga_api.services.pii_mask import pii_spans

MAX_TEXT = 5_000
CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff]")
_TURKISH_I = str.maketrans({"I": "ı", "İ": "i"})
_PART = re.compile(r"\w+|\s+|[^\w\s]")
_NONSPACE = re.compile(r"\S+")
_LABELS = ("[gizli]", "[ad]", "[e-posta]", "[telefon]", "[iban]", "[kimlik no]", "[kullanıcı]")
_NEUTRAL = "[…]"
_MASK_TOKEN = re.compile("|".join(map(re.escape, (*_LABELS, _NEUTRAL))))
_HANDLE = re.compile(r"(?<!\w)@[\w.]+")
_ORDER = re.compile(
    r"\b(?:sipariş|order)\s{0,4}(?:no|numara(?:sı|m)?|number|id)?[\s.:#-]{1,8}"
    r"(?=[A-Z0-9-]{0,63}[0-9])([A-Z0-9-]{4,64})",
    re.I,
)
_MOBILE = re.compile(r"(?<!\d)5\d{2}[\s.-]?\d{3}[\s.-]?\d{2}[\s.-]?\d{2}(?!\d)")
_INTRODUCED_NAME = re.compile(
    r"\b(?i:adım(?: soyadım)?|ismim|my name is)[\s:]+"
    r"([A-ZÇĞİÖŞÜ][^\W\d_]*(?:\s+[A-ZÇĞİÖŞÜ][^\W\d_]*){0,2})"
)


def clean_text(value: str) -> str:
    normalized = unicodedata.normalize("NFC", value)
    if not normalized.isprintable():
        normalized = "".join(
            " " if unicodedata.category(ch) in {"Cc", "Cf", "Cs"} else ch for ch in normalized
        )
    return " ".join(normalized.split())


def _fold(value: str) -> str:
    return value.translate(_TURKISH_I).casefold()


def _eligible(term: str) -> bool:
    return len(term) >= 3 and (
        any(ch.isalpha() for ch in term) or sum(ch.isdigit() for ch in term) >= 4
    )


@dataclass(slots=True)
class _Node:
    children: dict[str, int] = field(default_factory=dict)
    suffix: int = 0
    terms: list[tuple[str, int]] = field(default_factory=list)


class _KnownValues:
    """Aho–Corasick over words and separators in normalized text."""

    def __init__(self, private_values: Iterable[str], product_values: Iterable[str]) -> None:
        spellings: set[str] = set()
        for value in private_values:
            words = clean_text(value).split()
            if words:
                spellings.update(words)
                spellings.add(" ".join(words))
        self.terms = {_fold(term) for term in spellings}
        self.nodes = [_Node()]
        self.width = 1
        for term in spellings:
            parts = [_fold(part) for part in _PART.findall(term)]
            state = 0
            for part in parts:
                children = self.nodes[state].children
                if part not in children:
                    children[part] = len(self.nodes)
                    self.nodes.append(_Node())
                state = children[part]
            self.nodes[state].terms.append((_fold(term), len(parts)))
            self.width = max(self.width, len(parts))

        queue = deque(self.nodes[0].children.values())
        while queue:
            parent = self.nodes[queue.popleft()]
            for part, index in parent.children.items():
                node = self.nodes[index]
                node.suffix = self._advance(parent.suffix, part)
                node.terms.extend(self.nodes[node.suffix].terms)
                queue.append(index)
        self.protected = {
            term for product in product_values for _, _, term in self._matches(clean_text(product))
        }
        self.terms = {_fold(term) for term in spellings if _eligible(term)} - self.protected
        self.mixed = {term for term in self.terms if not self.protected.isdisjoint(term.split())}

    def _advance(self, state: int, part: str) -> int:
        while state and part not in self.nodes[state].children:
            state = self.nodes[state].suffix
        return self.nodes[state].children.get(part, 0)

    def _matches(self, text: str) -> Iterator[tuple[int, int, str]]:
        if not self.terms:
            return
        starts = [0] * self.width
        state = 0
        for pos, match in enumerate(_PART.finditer(text)):
            starts[pos % self.width] = match.start()
            piece = match[0]
            state = self._advance(state, _fold(piece))
            end = match.end()
            # _PART consumes each entire word; punctuation tokens need no outer word boundary.
            for term, size in self.nodes[state].terms:
                if term in self.terms:
                    yield starts[(pos - size + 1) % self.width], end, term

    def matches(self, text: str) -> Iterator[tuple[int, int, str]]:
        if not self.terms:
            return
        for start, end, term in self._matches(text):
            if term not in self.mixed:
                yield start, end, term
                continue
            first: int | None = None
            last = start
            for word in _NONSPACE.finditer(text, start, end):
                if _fold(word[0]) in self.protected:
                    if first is not None:
                        yield first, last, term
                        first = None
                else:
                    if first is None:
                        first = word.start()
                    last = word.end()
            if first is not None:
                yield first, last, term


def mask_text(value: str, private_values: Iterable[str], product_values: Iterable[str] = ()) -> str:
    known = _KnownValues(private_values, product_values)
    text = clean_text(value)
    spans = list(pii_spans(text))
    for pattern, group, label in (
        (_HANDLE, 0, "[kullanıcı]"),
        (_ORDER, 1, "[gizli]"),
        (_MOBILE, 0, "[telefon]"),
        (_INTRODUCED_NAME, 1, "[ad]"),
    ):
        spans.extend((*m.span(group), label) for m in pattern.finditer(text))
    unsafe_labels = {label for label in _LABELS if any(known.matches(label))}
    masked = _apply_masks(text, spans, known, unsafe_labels).strip()
    for _ in range(3):
        if len(masked) <= MAX_TEXT:
            return masked
        clipped = _clip_whole_masks(masked)
        if not known.terms:
            return clipped
        masked = _apply_masks(clipped, [], known, unsafe_labels)
    return _clip_whole_masks(masked)


def _apply_masks(
    text: str, spans: list[tuple[int, int, str]], known: _KnownValues, unsafe_labels: set[str]
) -> str:
    spans.extend((*m.span(), m[0]) for m in _MASK_TOKEN.finditer(text))
    spans.extend((start, end, "[gizli]") for start, end, _ in known.matches(text))
    spans.sort(key=lambda span: (span[0], -span[1], span[2] == "[gizli]", span[2]))

    pieces: list[str] = []
    end = 0
    for start, stop, label in spans:
        if pieces and start <= end:
            if stop > end:
                pieces[-1] = _NEUTRAL if "[gizli]" in unsafe_labels else "[gizli]"
                end = stop
        else:
            pieces.extend((text[end:start], _NEUTRAL if label in unsafe_labels else label))
            end = stop
    pieces.append(text[end:])
    return "".join(pieces)


def _clip_whole_masks(text: str) -> str:
    cut = MAX_TEXT
    start = text.rfind("[", 0, cut)
    if start >= 0 and (token := _MASK_TOKEN.match(text, start)) and token.end() > cut:
        cut = start
    return text[:cut]
