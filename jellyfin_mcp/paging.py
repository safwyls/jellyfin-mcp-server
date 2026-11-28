"""Walk /Items page by page for tools that inspect a whole library."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from .client import JellyfinClient

PAGE_SIZE = 200


@dataclass
class ScanStats:
    total: int = 0  # TotalRecordCount reported by Jellyfin
    inspected: int = 0  # items handed to the caller so far

    @property
    def complete(self) -> bool:
        """True when every matching item was inspected (no early stop, no max_scan cut)."""
        return self.inspected >= self.total


async def iter_items(
    jf: JellyfinClient,
    params: dict[str, Any],
    max_scan: int,
    stats: ScanStats,
    page_size: int = PAGE_SIZE,
) -> AsyncIterator[dict]:
    """Yield up to ``max_scan`` items from /Items, updating ``stats`` as it goes.

    The caller may stop early (``break``); ``stats.complete`` then reports False.
    """
    fetched = 0
    while fetched < max_scan:
        size = min(page_size, max_scan - fetched)
        data = await jf.get("/Items", params={**params, "StartIndex": fetched, "Limit": size})
        items = data.get("Items", [])
        stats.total = data.get("TotalRecordCount", stats.total)
        fetched += len(items)
        for item in items:
            stats.inspected += 1
            yield item
        if not items or fetched >= stats.total:
            return
