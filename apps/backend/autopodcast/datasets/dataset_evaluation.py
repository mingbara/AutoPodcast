"""Offline metrics for human reference text and raw ASR output."""

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from typing import TypedDict

from autopodcast.datasets.test_data import scripts_in

_HAN = r"\u3400-\u9fff\U00020000-\U000323af"
_WORD = re.compile(rf"[{_HAN}]+|[a-z]+(?:'[a-z]+)*|[0-9]+(?:\.[0-9]+)?")
_MIXED = re.compile(rf"[{_HAN}]|[a-z]+(?:'[a-z]+)*|[0-9]+(?:\.[0-9]+)?")
_ENGLISH = re.compile(r"[a-z]+(?:'[a-z]+)*")
_NUMERIC_GROUP = re.compile(r"(?<=\d),(?=\d{3}(?:\D|$))")


class Rate(TypedDict):
    errors: int
    deletions: int
    reference_tokens: int
    rate: float | None


class Scores(TypedDict):
    cer: Rate
    wer: Rate
    mer: Rate
    english_precision: float | None
    english_recall: float | None
    missing_language: list[str]


@dataclass(order=True, frozen=True)
class Distance:
    edits: int
    deletions: int


def _rate(reference: list[str], hypothesis: list[str]) -> Rate:
    column = [Distance(i, 0) for i in range(len(hypothesis) + 1)]
    for i, expected in enumerate(reference, 1):
        previous, column = column, [Distance(i, i)]
        for j, actual in enumerate(hypothesis, 1):
            delete = previous[j]
            insert = column[j - 1]
            replace = previous[j - 1]
            column.append(
                min(
                    Distance(delete.edits + 1, delete.deletions + 1),
                    Distance(insert.edits + 1, insert.deletions),
                    Distance(replace.edits + (expected != actual), replace.deletions),
                )
            )
    result = column[-1]
    return {
        "errors": result.edits,
        "deletions": result.deletions,
        "reference_tokens": len(reference),
        "rate": result.edits / len(reference) if reference else None,
    }


def _normalized(text: str, han_map: dict[int, str] | None) -> str:
    text = unicodedata.normalize("NFKC", text).casefold().replace("’", "'")
    if han_map is not None:
        text = text.translate(han_map)
    return _NUMERIC_GROUP.sub("", text)


def score(
    reference: str,
    raw: str,
    *,
    han_map: dict[int, str] | None = None,
    english_terms: set[str] | None = None,
) -> Scores:
    expected, actual = (_normalized(text, han_map) for text in (reference, raw))
    expected_mixed, actual_mixed = (_MIXED.findall(text) for text in (expected, actual))
    expected_english, actual_english = (
        Counter(
            word
            for word in _ENGLISH.findall(text)
            if english_terms is None or word in english_terms
        )
        for text in (expected, actual)
    )
    overlap = (expected_english & actual_english).total()
    return {
        "cer": _rate(list("".join(expected_mixed)), list("".join(actual_mixed))),
        "wer": _rate(_WORD.findall(expected), _WORD.findall(actual)),
        "mer": _rate(expected_mixed, actual_mixed),
        "english_precision": overlap / actual_english.total() if actual_english else None,
        "english_recall": overlap / expected_english.total() if expected_english else None,
        "missing_language": [
            language
            for language, before, after in zip(
                ("zh", "en"), scripts_in(expected), scripts_in(actual), strict=True
            )
            if before and not after
        ],
    }
