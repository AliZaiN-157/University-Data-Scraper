"""
Crawler + URL Classifier (Layer 1).

Discovers pages from a university domain using crawl4ai's deep crawling,
then classifies each discovered URL using a lightweight LLM call
(admissions | tuition | both | irrelevant).
Only classified pages are passed to the next layer.
"""

import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import List, Optional

import logfire
import structlog
from crawl4ai import AsyncWebCrawler, BrowserConfig, CrawlerRunConfig, CacheMode
from crawl4ai.content_scraping_strategy import LXMLWebScrapingStrategy
from crawl4ai.deep_crawling import BFSDeepCrawlStrategy
from crawl4ai.deep_crawling.scorers import KeywordRelevanceScorer

from etl.config import Settings
from etl.prompts import CLASSIFIER_PROMPT

logger = structlog.get_logger(__name__)


# Backoff for rate-limited classifier calls
_CLASSIFIER_BACKOFF_BASE = 2.0
_CLASSIFIER_BACKOFF_CAP = 30.0


def _classifier_backoff_sleep(attempt: int) -> None:
    """Sleep with exponential backoff for classifier rate limits."""
    wait = min(_CLASSIFIER_BACKOFF_BASE ** attempt, _CLASSIFIER_BACKOFF_CAP)
    logger.info("classifier_backoff", attempt=attempt, wait_seconds=wait)
    time.sleep(wait)


@dataclass
class ClassifiedPage:
    """A page that has been crawled and classified."""
    url: str
    page_type: str  # "admissions" | "tuition" | "both"
    title: str
    raw_html: str
    depth: int = 0
    status_code: str = ""
    scraped_at: str = ""


def _build_keyword_scorer() -> KeywordRelevanceScorer:
    """Build a scorer that prioritizes admissions/tuition related pages."""
    settings = Settings()
    all_keywords = list(set(settings.admissions_keywords + settings.tuition_keywords))
    return KeywordRelevanceScorer(keywords=all_keywords, weight=0.7)


def _classify_url_via_llm(
    url: str,
    title: str,
    snippet: str,
    classifier_client: Optional[object] = None,
    max_retries: int = 3,
) -> str:
    """
    Classify a URL using a lightweight LLM call with retry + exponential backoff.
    Returns "admissions", "tuition", "both", or "irrelevant".
    Falls back to keyword-based classification on failure.
    """
    if classifier_client is not None:
        prompt = CLASSIFIER_PROMPT.format(url=url, title=title, snippet=snippet)
        settings = Settings()
        for attempt in range(max_retries):
            try:
                response = classifier_client.models.generate_content(
                    model=settings.gemini_model,
                    contents=prompt,
                )
                label = response.text.strip().lower().strip('"').strip("'")
                if label in ("admissions", "tuition", "both", "irrelevant"):
                    return label
                logger.debug("classifier_unexpected_label", url=url, label=label)
                break
            except Exception as e:
                msg = str(e).lower()
                if "429" in msg or "resource_exhausted" in msg or "rate_limit" in msg or "quota exceeded" in msg:
                    _classifier_backoff_sleep(attempt + 1)
                else:
                    logger.warning("classifier_llm_failed", url=url, attempt=attempt, error=str(e))
                    break

    # Fallback: keyword-based classification
    return _classify_via_keywords(url, title, snippet)


def _classify_via_keywords(url: str, title: str, snippet: str) -> str:
    """Fallback classification using keyword matching."""
    settings = Settings()
    text_lower = f"{url} {title} {snippet[:500]}".lower()

    admissions_score = sum(
        3 if kw.lower() in url.lower() else
        2 if kw.lower() in title.lower() else
        0.5 if kw.lower() in text_lower else 0
        for kw in settings.admissions_keywords
    )
    tuition_score = sum(
        3 if kw.lower() in url.lower() else
        2 if kw.lower() in title.lower() else
        0.5 if kw.lower() in text_lower else 0
        for kw in settings.tuition_keywords
    )

    is_admissions = admissions_score >= 1.5
    is_tuition = tuition_score >= 1.5

    if is_admissions and is_tuition:
        return "both"
    if is_admissions:
        return "admissions"
    if is_tuition:
        return "tuition"
    return "irrelevant"


class Crawler:
    """
    Discovers and classifies pages from a university domain.

    Architecture:
    1. Perform deep crawl using crawl4ai (BFS, max depth 2)
    2. For each discovered URL, use a lightweight LLM call to classify it
    3. Only keep pages classified as admissions, tuition, or both
    4. Discard irrelevant pages
    """

    def __init__(self):
        self.browser_config = BrowserConfig(
            headless=True,
            verbose=False,
            text_mode=True,
        )

    async def discover(self, domain: str) -> List[ClassifiedPage]:
        """
        Discover and classify pages from a university domain.

        Returns only classified pages (admissions, tuition, both).
        Irrelevant pages are discarded.
        """
        if not domain.startswith(("http://", "https://")):
            domain = f"https://{domain}"

        settings = Settings()
        keyword_scorer = _build_keyword_scorer()
        deep_strategy = BFSDeepCrawlStrategy(
            max_depth=settings.max_crawl_depth,
            include_external=False,
            max_pages=settings.max_pages_per_domain,
            url_scorer=keyword_scorer,
        )

        run_config = CrawlerRunConfig(
            deep_crawl_strategy=deep_strategy,
            scraping_strategy=LXMLWebScrapingStrategy(),
            cache_mode=CacheMode.BYPASS,
            verbose=False,
            stream=False,
        )

        logger.info("crawl_start", domain=domain, max_depth=settings.max_crawl_depth,
                     max_pages=settings.max_pages_per_domain)

        scraped_at = datetime.now(timezone.utc).isoformat()
        raw_pages: List[dict] = []

        with logfire.span("crawl4ai_deep_crawl", domain=domain) as crawl_span:
            async with AsyncWebCrawler(config=self.browser_config) as crawler:
                crawl_results = await crawler.arun(domain, config=run_config)

            if isinstance(crawl_results, list):
                raw_pages = list(crawl_results)
            elif crawl_results is not None:
                raw_pages = [crawl_results]

            crawl_span.set_attribute("raw_pages", len(raw_pages))

        logger.info("crawl_complete", domain=domain, raw_pages=len(raw_pages))

        # Parse each result and classify
        classified_pages: List[ClassifiedPage] = []

        # Reuse a single classifier client for all classifications
        classifier_client = self._init_classifier_client()

        for page_result in raw_pages:
            parsed = self._parse_result(page_result, scraped_at)
            if parsed is None:
                continue

            url, title, raw_html, snippet = parsed

            # Classify the page
            with logfire.span("classify_page", url=url, title=title) as cls_span:
                page_type = _classify_url_via_llm(url, title, snippet, classifier_client)
                cls_span.set_attribute("page_type", page_type)

            if page_type == "irrelevant":
                logger.debug("page_irrelevant_skipped", url=url, title=title)
                continue

            classified_pages.append(ClassifiedPage(
                url=url,
                page_type=page_type,
                title=title,
                raw_html=raw_html,
                depth=self._get_depth(page_result),
                status_code=str(getattr(page_result, "status_code", "") or ""),
                scraped_at=scraped_at,
            ))

        logger.info(
            "classification_done",
            domain=domain,
            total_crawled=len(raw_pages),
            classified=len(classified_pages),
            types={t: sum(1 for p in classified_pages if p.page_type == t)
                   for t in ("admissions", "tuition", "both")},
            urls=[p.url for p in classified_pages],
        )

        return classified_pages

    def _parse_result(self, page_result, scraped_at: str) -> Optional[tuple]:
        """Parse a crawl result into (url, title, raw_html, snippet)."""
        try:
            url = getattr(page_result, "url", "")
            if not url:
                return None

            raw_html = getattr(page_result, "html", "") or ""

            markdown = getattr(page_result, "markdown", "")
            if isinstance(markdown, str):
                md_text = markdown
            elif hasattr(markdown, "raw_markdown"):
                md_text = markdown.raw_markdown or ""
            else:
                md_text = str(markdown)

            metadata = getattr(page_result, "metadata", {}) or {}
            title = ""
            if isinstance(metadata, dict):
                title = metadata.get("title", "")
            if not title:
                title_match = re.search(r"^#\s+(.+)$", md_text, re.MULTILINE)
                if title_match:
                    title = title_match.group(1).strip()

            # First 200 chars of body text as snippet for classifier
            snippet = md_text[:200].strip()

            return url, title, raw_html, snippet

        except Exception as e:
            logger.warning("parse_crawl_result_failed", error=str(e))
            return None

    def _init_classifier_client(self):
        """Initialize a shared Gemini client for URL classification."""
        try:
            from google import genai
            settings = Settings()
            if settings.gemini_api_key:
                return genai.Client(api_key=settings.gemini_api_key)
        except Exception as e:
            logger.warning("classifier_client_init_failed", error=str(e))
        return None

    @staticmethod
    def _get_depth(page_result) -> int:
        metadata = getattr(page_result, "metadata", {}) or {}
        if isinstance(metadata, dict):
            return metadata.get("depth", 0)
        return 0
