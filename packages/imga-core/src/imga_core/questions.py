"""Question form shared by candidate selection and the content-type fallback."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

from imga_core.text_utils import normalize_turkish

# Türkçe alfabenin yanına circumflex varyantları (â/î/û) eklenir —
# bazı gövdeler ('hâlâ' gibi) şapkalı harf taşıyor; eklenmezse
# tokenizer sözcüğü şapka noktasında bölerdi.
TURKISH_WORD_RE: Final[re.Pattern[str]] = re.compile(r"[a-zçğıöşüâîû]+")

_INTERROGATIVE_PRONOUNS: Final[frozenset[str]] = frozenset(
    {
        "ne",
        "nasıl",
        "nasil",
        "neden",
        "niye",
        "nerede",
        "nereden",
        "kaç",
        "kac",
        "hangi",
        "kim",
    }
)

# Soru eki 'mi' — ünlü uyumuyla dört biçim (mi/mı/mu/mü), yalın ya da
# şahıs/zaman ekli (miyim, mısınız, miydi, muymuş, midir...). Türkçe
# yazım kuralı gereği bu ek fiile BİTİŞMEZ, ayrı yazılır — tokenizer'da
# (``TURKISH_WORD_RE``) her zaman kendi başına bir token olarak görünür. Regex
# TAM token eşleşmesi arar (``fullmatch``): 'mı' ile BAŞLAYIP farklı bir
# ekle DEVAM EDEN gerçek sözcükleri ('mısır'=corn, 'resmi'=official,
# 'mide'=stomach, 'milyon') yanlış yakalamaz — o sözcüklerin ikinci
# hecesi aşağıdaki ek listesinde YOKTUR.
_QUESTION_PARTICLE_RE: Final[re.Pattern[str]] = re.compile(
    r"mi(?:yim|sin|yiz|siniz|ydim|ydin|ydi|ydik|ydiniz|ydiler|"
    r"ymişim|ymişsin|ymiş|ymişiz|ymişsiniz|ymişler|dir)?"
    r"|mı(?:yım|sın|yız|sınız|ydım|ydın|ydı|ydık|ydınız|ydılar|"
    r"ymışım|ymışsın|ymış|ymışız|ymışsınız|ymışlar|dır)?"
    r"|mu(?:yum|sun|yuz|sunuz|ydum|ydun|ydu|yduk|ydunuz|ydular|"
    r"ymuşum|ymuşsun|ymuş|ymuşuz|ymuşsunuz|ymuşlar|dur)?"
    r"|mü(?:yüm|sün|yüz|sünüz|ydüm|ydün|ydü|ydük|ydünüz|ydüler|"
    r"ymüşüm|ymüşsün|ymüş|ymüşüz|ymüşsünüz|ymüşler|dür)?"
)


def _has_interrogative_signal(tokens: list[str]) -> bool:
    return any(
        token in _INTERROGATIVE_PRONOUNS or _QUESTION_PARTICLE_RE.fullmatch(token)
        for token in tokens
    )


def is_question_form(normalized: str, tokens: list[str]) -> bool:
    """Apply the original Turkish question rule to normalized text and its word tokens."""
    if "?" in normalized:
        return normalized.endswith("?") or _has_interrogative_signal(tokens)
    return bool(tokens) and _QUESTION_PARTICLE_RE.fullmatch(tokens[-1]) is not None


def is_question_candidate(text: str, q_main: bool | None) -> bool:
    if q_main is True:
        return True
    normalized = normalize_turkish(text).strip()
    return is_question_form(normalized, TURKISH_WORD_RE.findall(normalized))


@dataclass(frozen=True, slots=True)
class QuestionDecision:
    q_main: bool | None
    candidate: bool
    g_second: bool | None

    @property
    def genuine_question(self) -> bool | None:
        return self.q_main if self.g_second is None else self.g_second
