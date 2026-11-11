from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Dict, Iterable, List, MutableSet, Tuple

from .models import CommentRecord


URL_ONLY = re.compile(r"^\s*(?:https?://|www\.)\S+\s*$", re.IGNORECASE)
PROMOTION = re.compile(
    r"\b(?:whatsapp|telegram)\b.{0,35}\b(?:contact|number|dm|message|join)\b|"
    r"\b(?:guaranteed cure|earn money fast|click my profile|subscribe my channel)\b",
    re.IGNORECASE,
)
BOILERPLATE = re.compile(r"^(?:first|nice|wow|ok|okay|done|super)+[.! ]*$", re.IGNORECASE)


@dataclass(frozen=True)
class CleaningDecision:
    keep: bool
    reason: str
    normalized_text: str


def normalized_duplicate_key(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text).casefold()
    normalized = re.sub(r"\s+", " ", normalized).strip()
    return normalized


def _has_letter_or_number(text: str) -> bool:
    return any(unicodedata.category(char)[0] in {"L", "N"} for char in text)


def clean_comment(text: str, seen_texts: MutableSet[str]) -> CleaningDecision:
    stripped = text.strip()
    key = normalized_duplicate_key(stripped)
    if not stripped:
        return CleaningDecision(False, "EMPTY", key)
    if not _has_letter_or_number(stripped):
        return CleaningDecision(False, "EMOJI_OR_SYMBOL_ONLY", key)
    if URL_ONLY.match(stripped):
        return CleaningDecision(False, "URL_ONLY", key)
    if PROMOTION.search(stripped):
        return CleaningDecision(False, "OBVIOUS_PROMOTION_OR_SPAM", key)
    if BOILERPLATE.match(stripped):
        return CleaningDecision(False, "MEANINGLESS_BOILERPLATE", key)
    if key in seen_texts:
        return CleaningDecision(False, "DUPLICATE_TEXT", key)
    seen_texts.add(key)
    return CleaningDecision(True, "SUBSTANTIVE", key)


def clean_comments(
    comments: Iterable[CommentRecord], seen_texts: MutableSet[str]
) -> Tuple[List[CommentRecord], List[Dict[str, str]]]:
    kept: List[CommentRecord] = []
    rejected: List[Dict[str, str]] = []
    for comment in comments:
        decision = clean_comment(comment.comment_text, seen_texts)
        if decision.keep:
            kept.append(comment)
        else:
            rejected.append(
                {
                    "comment_id": comment.comment_id,
                    "video_id": comment.video_id,
                    "reason": decision.reason,
                }
            )
    return kept, rejected
