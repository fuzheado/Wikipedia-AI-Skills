#!/usr/bin/env python3
"""
ws_proofread_checker.py — Query Wikisource proofreading status.

Provides:
  - ProofreadChecker: query proofreading stats for an Index, list pages by
    quality, and get individual page status

API modules used (all verified against live paraminfo; there is no
`prop=proofreadinfo` and no `list=proofreadpages` — ProofreadPage exposes
`prop=proofread` for Page: pages and `meta=proofreadinfo` for namespace IDs
and quality-level labels):

    action=query&meta=proofreadinfo&prpiprop=namespaces
    action=query&generator=allpages&gapnamespace=<Page ns>
        &gapprefix=<Index dbkey>/&prop=proofread

Usage:
    from ws_proofread_checker import ProofreadChecker

    checker = ProofreadChecker("en")
    stats = checker.get_work_stats("Index:Pride and Prejudice.djvu")
    # stats == {"total": 400, "without_text": 10, "not_proofread": 5,
    #           "problematic": 5, "proofread": 200, "validated": 180,
    #           "percent_done": 95.0}

    pages = checker.get_pages_by_quality("Index:Pride and Prejudice.djvu", quality=3)
    # pages == [{"title": "Page:Pride and Prejudice.djvu/1", "quality": 3}, ...]

    status = checker.get_page_status("Page:Pride and Prejudice.djvu/1")
    # status == {"title": "Page:Pride and Prejudice.djvu/1",
    #            "quality": 3, "quality_label": "Proofread"}
"""

from typing import Optional
import requests


class ProofreadChecker:
    """Query Wikisource proofreading status via the API."""

    # Live `meta=proofreadinfo&prpiprop=qualitylevels` labels (default config).
    QUALITY_LABELS = {
        0: "Without text",
        1: "Not proofread",
        2: "Problematic",
        3: "Proofread",
        4: "Validated",
    }

    _STAT_KEYS = {
        0: "without_text",
        1: "not_proofread",
        2: "problematic",
        3: "proofread",
        4: "validated",
    }

    def __init__(self, wiki: str = "en", user_agent: str = ""):
        """
        Args:
            wiki: Language code (e.g., 'en', 'fr', 'de')
            user_agent: Custom User-Agent string
        """
        self.api = f"https://{wiki}.wikisource.org/w/api.php"
        default_ua = "ProofreadChecker/1.0 (https://example.com; user@example.com)"
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": user_agent or default_ua,
        })
        self._page_namespace_id: Optional[int] = None

    def _query(self, params: dict) -> dict:
        """Run one query-module request and return the decoded JSON."""
        resp = self.session.get(self.api, params=dict(
            params, action="query", format="json"))
        resp.raise_for_status()
        return resp.json()

    def _page_namespace(self) -> int:
        """Page namespace ID for this wiki (not portable — resolve it first)."""
        if self._page_namespace_id is None:
            data = self._query({"meta": "proofreadinfo",
                                "prpiprop": "namespaces"})
            ns = (data.get("query", {})
                      .get("proofreadnamespaces", {})
                      .get("page", {})
                      .get("id"))
            self._page_namespace_id = int(ns) if ns is not None else 104
        return self._page_namespace_id

    @staticmethod
    def _index_prefix(index_title: str) -> str:
        """`Index:Foo.djvu` -> `Foo.djvu/` (the title prefix of its Page: pages)."""
        title = index_title.strip()
        if title.lower().startswith("index:"):
            title = title.split(":", 1)[1]
        return title.replace(" ", "_") + "/"

    def _index_pages(self, index_title: str) -> list[dict]:
        """Every Page: page of an Index, with its proofreading quality.

        Uses `generator=allpages` (Page namespace + Index dbkey prefix) plus
        `prop=proofread`, following continuation until exhausted.
        """
        params = {
            "generator": "allpages",
            "gapnamespace": str(self._page_namespace()),
            "gapprefix": self._index_prefix(index_title),
            "gaplimit": "max",
            "prop": "proofread",
        }
        pages: list[dict] = []
        cont: dict = {}
        while True:
            data = self._query(dict(params, **cont))
            for page_data in data.get("query", {}).get("pages", {}).values():
                quality = page_data.get("proofread", {}).get("quality", 0)
                pages.append({
                    "title": page_data.get("title", ""),
                    "quality": int(quality),
                })
            nxt = data.get("continue") or {}
            if not nxt.get("gapcontinue"):
                break
            cont = {k: v for k, v in nxt.items()
                    if k in ("gapcontinue", "continue")}
        return pages

    def get_work_stats(self, index_title: str) -> dict:
        """
        Get proofreading statistics for a work.

        Args:
            index_title: Index page title (e.g., 'Index:Example Book.pdf')

        Returns:
            {"total": N, "without_text": N, "not_proofread": N,
             "problematic": N, "proofread": N, "validated": N,
             "percent_done": float}
        """
        stats = {
            "without_text": 0,
            "not_proofread": 0,
            "problematic": 0,
            "proofread": 0,
            "validated": 0,
            "total": 0,
            "percent_done": 0.0,
        }
        for page in self._index_pages(index_title):
            key = self._STAT_KEYS.get(page["quality"])
            if key:
                stats[key] += 1
            stats["total"] += 1

        if stats["total"] > 0:
            done = stats["proofread"] + stats["validated"]
            stats["percent_done"] = round(done / stats["total"] * 100, 1)

        return stats

    def get_page_status(self, page_title: str) -> dict:
        """
        Get the proofread status of a single Page: page.

        Args:
            page_title: Page title (e.g., 'Page:Example/1')

        Returns:
            {"title": str, "quality": int, "quality_label": str}
        """
        data = self._query({
            "titles": page_title,
            "prop": "proofread",
        })

        pages = data.get("query", {}).get("pages", {})
        for pid, pdata in pages.items():
            if pid != "-1":
                quality = pdata.get("proofread", {}).get("quality", 0)
                return {
                    "title": pdata.get("title", page_title),
                    "quality": int(quality),
                    "quality_label": self.QUALITY_LABELS.get(quality, "Unknown"),
                }
        return {"title": page_title, "quality": None, "quality_label": "Not found"}

    def get_pages_by_quality(self, index_title: str, quality: int) -> list[dict]:
        """
        List all pages in an Index at a specific quality level.

        Args:
            index_title: Index page title
            quality: Quality level (0-4)

        Returns:
            List of {"title": str, "quality": int}
        """
        return [page for page in self._index_pages(index_title)
                if page["quality"] == int(quality)]

    def get_progress_summary(self, index_title: str) -> str:
        """Return a human-readable progress summary string."""
        stats = self.get_work_stats(index_title)
        if stats["total"] == 0:
            return f"No pages found for {index_title}"
        return (
            f"{stats['total']} pages • "
            f"{stats['validated']} validated • "
            f"{stats['proofread']} proofread • "
            f"{stats['problematic']} problematic • "
            f"{stats['not_proofread']} not proofread • "
            f"{stats['without_text']} without text • "
            f"{stats['percent_done']}% complete"
        )
