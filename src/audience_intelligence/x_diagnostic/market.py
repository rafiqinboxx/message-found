from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Iterable

from .models import XPost


STRONG_INDIA = re.compile(
    r"\b(?:india|indian|delhi|mumbai|bengaluru|bangalore|chennai|hyderabad|pune|"
    r"kolkata|thane|bhubaneswar|odisha|cibil|rbi|hdfc|icici|sbi|nifty|sensex|jio|"
    r"bajaj\s*finserv|finminindia|upcm)\b",
    re.IGNORECASE,
)
WEAK_CURRENCY = re.compile(r"₹|\b(?:inr|rupees?|lakhs?|lacs?|crores?)\b", re.IGNORECASE)
INDIA_COMMERCE = re.compile(r"\b(?:flipkart|phonepe|paytm|epf|ppf|nps|sip)\b", re.IGNORECASE)
ADJACENT = re.compile(
    r"\b(?:pakistan|lahore|karachi|islamabad|pkr|dollar|usd|united states|uk|"
    r"hellesdon|heron house)\b",
    re.IGNORECASE,
)
IDENTITY_ONLY = re.compile(r"\bindian\s+(?:hiring\s+)?(?:managers?|panels?|recruiters?)\b", re.IGNORECASE)


@dataclass(frozen=True)
class MarketDecision:
    eligible: bool
    reason: str
    signals: tuple[str, ...]


def assess_india_market(post: XPost, context_texts: Iterable[str] = ()) -> MarketDecision:
    combined = "\n".join([post.text, *context_texts])
    adjacent = bool(ADJACENT.search(combined))
    strong = sorted({match.group(0) for match in STRONG_INDIA.finditer(combined)})
    weak = bool(WEAK_CURRENCY.search(combined))
    commerce = bool(INDIA_COMMERCE.search(combined))
    if adjacent and not strong:
        return MarketDecision(False, "CLEAR_ADJACENT_MARKET", ("ADJACENT_MARKET",))
    if strong and {item.casefold() for item in strong} == {"indian"} and IDENTITY_ONLY.search(combined):
        return MarketDecision(False, "INDIAN_IDENTITY_REFERENCE_IS_NOT_MARKET_PROOF", ("IDENTITY_REFERENCE_ONLY",))
    if strong:
        return MarketDecision(True, "DEFENSIBLE_INDIA_TEXT_OR_CONTEXT", tuple(["INDIA_STRONG", *strong]))
    if weak and commerce:
        return MarketDecision(True, "COMBINED_INDIA_CURRENCY_AND_MARKET_CUE", ("INDIA_WEAK_COMBINATION",))
    if weak:
        return MarketDecision(False, "CURRENCY_OR_NUMBERING_ALONE_IS_NOT_MARKET_PROOF", ("WEAK_CURRENCY_ONLY",))
    return MarketDecision(False, "QUERY_PROVENANCE_ONLY", ())
