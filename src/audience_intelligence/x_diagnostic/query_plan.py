from __future__ import annotations

from dataclasses import asdict, dataclass
import re
from typing import List, Sequence, Tuple

from .config import ResearchConcept


@dataclass(frozen=True)
class XQuery:
    query_id: str
    concept_id: str
    discovery_role: str
    query: str
    max_results: int


def lint_x_query(query: str) -> None:
    """Reject mechanical syntax hazards before any X request is attempted."""
    if not query or len(query) > 1024:
        raise ValueError("X query must be non-empty and at most 1024 characters")
    if "₹" in query:
        raise ValueError("X query contains unsupported executable token: ₹")
    depth = 0
    in_quote = False
    escaped = False
    for character in query:
        if escaped:
            escaped = False
            continue
        if character == "\\" and in_quote:
            escaped = True
            continue
        if character == '"':
            in_quote = not in_quote
        elif not in_quote and character == "(":
            depth += 1
        elif not in_quote and character == ")":
            depth -= 1
            if depth < 0:
                raise ValueError("X query has an unmatched closing parenthesis")
    if in_quote:
        raise ValueError("X query has an unmatched quote")
    if depth:
        raise ValueError("X query has unmatched parentheses")
    if re.search(r"\(\s*OR\b|\bOR\s*\)|\bOR\s+OR\b|\(\s*\)", query):
        raise ValueError("X query has an invalid OR/group structure")


def compile_x_query(base_query: str, operators: str) -> str:
    """Compose a concept query without the parser-breaking redundant outer group."""
    query = " ".join(f"{base_query.strip()} {operators.strip()}".split())
    query = normalize_query_format(query)
    lint_x_query(query)
    return query


def normalize_query_format(query: str) -> str:
    # Paired typographic quotation delimiters and redundant grouping only.
    # Never invent terms, strip predicates, balance missing delimiters or remove currency.
    if query.count('“') != query.count('”'):
        raise ValueError('X query has unmatched typographic quotes')
    if query.count('“'):
        query = query.replace('“', '"').replace('”', '"')
    return _strip_redundant_outer_group(query)


def repair_x_query_syntax(query: str) -> Tuple[str, str]:
    """Apply only semantics-preserving repairs known from X parser errors."""
    repaired = query
    reasons: List[str] = []
    if "₹" in repaired:
        repaired = re.sub(r"\s+OR\s+₹(?=\s|\))", "", repaired)
        repaired = re.sub(r"(?<=\()\s*₹\s+OR\s+", "", repaired)
        repaired = repaired.replace("₹", "")
        reasons.append("REMOVED_UNSUPPORTED_RUPEE_SYMBOL_TOKEN")
    stripped = _strip_redundant_outer_group(repaired)
    if stripped != repaired:
        repaired = stripped
        reasons.append("REMOVED_REDUNDANT_OUTER_GROUP")
    repaired = " ".join(repaired.split())
    lint_x_query(repaired)
    return repaired, " + ".join(reasons)


def _strip_redundant_outer_group(query: str) -> str:
    text = query.strip()
    if not text.startswith("(("):
        return text
    depth = 0
    in_quote = False
    escaped = False
    for index, character in enumerate(text):
        if escaped:
            escaped = False
            continue
        if character == "\\" and in_quote:
            escaped = True
            continue
        if character == '"':
            in_quote = not in_quote
        elif not in_quote and character == "(":
            depth += 1
        elif not in_quote and character == ")":
            depth -= 1
            if depth == 0:
                inner = text[1:index].strip()
                suffix = text[index + 1:].strip()
                if inner.startswith("(") and inner.endswith(")") and suffix:
                    return f"{inner} {suffix}"
                return text
    return text


def build_query_plan(
    concepts: Sequence[ResearchConcept], *, anchor_results: int,
    direct_reply_results: int, quote_results: int,
) -> List[XQuery]:
    plan: List[XQuery] = []
    for concept in concepts:
        plan.extend((
            XQuery(
                query_id=f"{concept.concept_id}_anchor", concept_id=concept.concept_id,
                discovery_role="TOPICAL_ANCHOR",
                query=compile_x_query(concept.base_query, "-is:retweet -is:reply -is:quote"),
                max_results=anchor_results,
            ),
            XQuery(
                query_id=f"{concept.concept_id}_reply_supplement",
                concept_id=concept.concept_id,
                discovery_role="DIRECT_REPLY_SUPPLEMENT",
                query=compile_x_query(concept.base_query, "is:reply -is:retweet"),
                max_results=direct_reply_results,
            ),
            XQuery(
                query_id=f"{concept.concept_id}_quote", concept_id=concept.concept_id,
                discovery_role="QUOTE_CONTRIBUTION",
                query=compile_x_query(concept.base_query, "is:quote -is:retweet"),
                max_results=quote_results,
            ),
        ))
    return plan


def build_conversation_expansion_queries(
    anchor_posts: Sequence[object], concepts: Sequence[ResearchConcept], *,
    anchors_per_concept: int, results_per_query: int,
) -> List[XQuery]:
    """Build one bounded non-lexical reply query per concept.

    Anchor order comes from Full-Archive Search. A positive reply_count is used
    only as a capacity check, never as an evidence-quality score.
    """
    output: List[XQuery] = []
    for concept in concepts:
        anchor_query_id = f"{concept.concept_id}_anchor"
        candidates = [
            post for post in anchor_posts
            if getattr(post, "object_type", "") == "ORIGINAL"
            and anchor_query_id in getattr(post, "query_ids", ())
        ]
        with_replies = [
            post for post in candidates
            if int(getattr(post, "public_metrics", {}).get("reply_count", 0) or 0) > 0
        ]
        chosen = (with_replies or candidates)[:anchors_per_concept]
        conversation_ids = list(dict.fromkeys(
            str(getattr(post, "conversation_id")) for post in chosen
        ))
        if not conversation_ids:
            continue
        if any(not re.fullmatch(r"\d+", item) for item in conversation_ids):
            raise ValueError("conversation_id must be numeric before query compilation")
        expression = " OR ".join(f"conversation_id:{item}" for item in conversation_ids)
        output.append(XQuery(
            query_id=f"{concept.concept_id}_conversation_replies",
            concept_id=concept.concept_id,
            discovery_role="ANCHOR_CONVERSATION_EXPANSION",
            query=compile_x_query(f"({expression})", "is:reply -is:retweet"),
            max_results=results_per_query,
        ))
    return output


def query_rows(plan: Sequence[XQuery]) -> List[dict]:
    return [asdict(item) for item in plan]


def lint_query_plan(plan: Sequence[XQuery]) -> None:
    for item in plan:
        lint_x_query(item.query)


def lint_conversation_expansion_template() -> None:
    compile_x_query(
        "(conversation_id:100000000000000001 OR conversation_id:100000000000000002)",
        "is:reply -is:retweet",
    )
