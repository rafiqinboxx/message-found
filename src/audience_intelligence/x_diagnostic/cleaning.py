from __future__ import annotations

from dataclasses import dataclass
import re
import unicodedata
from collections import defaultdict, deque
from datetime import datetime
from typing import Deque, Dict, Iterable, List, MutableSet, Sequence, Tuple

from .models import XPost


URL_ONLY = re.compile(r"^\s*(?:https?://|www\.)\S+\s*$", re.IGNORECASE)
PROMOTION = re.compile(
    r"\b(?:telegram|whatsapp|dm me|join my|paid course|mentorship|referral code|"
    r"guaranteed returns?|sure shot|trading signals?|crypto signals?)\b|"
    r"\b(?:buy|enrol+l?|subscribe)\b.{0,30}\b(?:course|channel|service)\b",
    re.IGNORECASE,
)
RESHARE_PREFIX = re.compile(r"^\s*RT\s+@", re.IGNORECASE)


@dataclass(frozen=True)
class CleaningDecision:
    keep: bool
    reason: str
    fingerprint: str


def _has_letter_or_number(text: str) -> bool:
    return any(unicodedata.category(char)[0] in {"L", "N"} for char in text)


def content_fingerprint(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    text = re.sub(r"https?://\S+|www\.\S+|@[\w_]+", " ", text)
    text = re.sub(r"[#\W_]+", " ", text, flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip()


def clean_post(post: XPost, seen: MutableSet[str]) -> CleaningDecision:
    text = post.text.strip()
    fingerprint = content_fingerprint(text)
    if not text:
        return CleaningDecision(False, "EMPTY", fingerprint)
    if not _has_letter_or_number(text):
        return CleaningDecision(False, "EMOJI_OR_SYMBOL_ONLY", fingerprint)
    if URL_ONLY.match(text):
        return CleaningDecision(False, "URL_ONLY", fingerprint)
    if RESHARE_PREFIX.match(text):
        return CleaningDecision(False, "REPOST", fingerprint)
    if PROMOTION.search(text):
        return CleaningDecision(False, "OBVIOUS_FINANCE_OR_COURSE_PROMOTION", fingerprint)
    if post.object_type == "QUOTE" and len(fingerprint.split()) < 2:
        return CleaningDecision(False, "NEGLIGIBLE_QUOTE_CONTRIBUTION", fingerprint)
    if fingerprint in seen:
        return CleaningDecision(False, "DUPLICATE_OR_COPIED_CONTENT", fingerprint)
    seen.add(fingerprint)
    return CleaningDecision(True, "SUBSTANTIVE", fingerprint)


def clean_posts(posts: Iterable[XPost]) -> Tuple[List[XPost], List[Dict[str, str]]]:
    kept: List[XPost] = []
    rejected: List[Dict[str, str]] = []
    seen: set[str] = set()
    for post in posts:
        decision = clean_post(post, seen)
        if decision.keep:
            kept.append(post)
        else:
            rejected.append({
                "post_id": post.post_id, "conversation_id": post.conversation_id,
                "reason": decision.reason,
            })
    return kept, rejected


def select_balanced(
    posts: Sequence[XPost], *, target: int, max_per_conversation: int,
) -> List[XPost]:
    """Concept/surface/time round-robin with a soft conversation cap.

    A post is assigned to every applicable concept/surface/time stratum, then
    consumed once from the least-filled strata. This replaces the historical
    reverse query-ID sort that allowed later concept IDs to erase FF01/FF02.
    The conversation cap is relaxed only when the balanced first pass cannot
    reach the requested target.
    """
    pools: Dict[Tuple[str, str, str], Deque[XPost]] = defaultdict(deque)
    for post in sorted(posts, key=lambda item: (_time_bucket(item.created_at), item.created_at, item.post_id)):
        concepts = tuple(sorted(post.concept_ids)) or ("UNASSIGNED",)
        for concept in concepts:
            pools[(concept, post.object_type, _time_bucket(post.created_at))].append(post)
    keys = sorted(pools)
    selected: List[XPost] = []
    used: set[str] = set()
    conversations: dict[str, int] = {}
    for enforce_caps in (True, False):
        progressed = True
        while progressed:
            progressed = False
            for key in keys:
                pool = pools[key]
                candidate = None
                for _ in range(len(pool)):
                    post = pool.popleft()
                    pool.append(post)
                    if post.post_id in used:
                        continue
                    if enforce_caps and conversations.get(post.conversation_id, 0) >= max_per_conversation:
                        continue
                    candidate = post
                    break
                if candidate is None:
                    continue
                selected.append(candidate)
                used.add(candidate.post_id)
                conversations[candidate.conversation_id] = conversations.get(candidate.conversation_id, 0) + 1
                progressed = True
                if len(selected) >= target:
                    return selected
    return selected


def _time_bucket(created_at: str) -> str:
    try:
        parsed = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        return f"{parsed.year:04d}-{parsed.month:02d}"
    except ValueError:
        return "UNKNOWN"
