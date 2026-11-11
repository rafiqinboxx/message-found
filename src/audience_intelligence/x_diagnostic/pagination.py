from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Mapping, Optional, Sequence

from .models import XPost


@dataclass(frozen=True)
class SearchPage:
    posts: Sequence[XPost]
    included: Mapping[str, XPost]
    next_token: str = ""


@dataclass(frozen=True)
class PaginatedSearchResult:
    posts: Sequence[XPost]
    included: Mapping[str, XPost]
    pages_read: int
    next_token: str
    exhausted: bool


def collect_controlled_pages(
    fetch_page: Callable[[str], SearchPage], *, maximum_pages: int,
    maximum_posts: int, resume_token: str = "",
    on_page: Optional[Callable[[SearchPage, int], None]] = None,
) -> PaginatedSearchResult:
    """Read bounded search-result pages; never crawl a whole conversation."""
    if maximum_pages <= 0 or maximum_posts <= 0:
        raise ValueError("pagination bounds must be positive")
    token = resume_token
    pages = 0
    by_id: dict[str, XPost] = {}
    included: dict[str, XPost] = {}
    while pages < maximum_pages and len(by_id) < maximum_posts:
        page = fetch_page(token)
        pages += 1
        if on_page:
            on_page(page, pages)
        included.update(page.included)
        for post in page.posts:
            by_id.setdefault(post.post_id, post)
            if len(by_id) >= maximum_posts:
                break
        token = page.next_token
        if not token:
            break
    return PaginatedSearchResult(
        posts=tuple(by_id.values()), included=included, pages_read=pages,
        next_token=token, exhausted=not bool(token),
    )
