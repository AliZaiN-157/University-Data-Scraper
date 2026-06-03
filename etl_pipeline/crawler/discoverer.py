import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import List, Optional, Tuple

import logfire
import structlog
from crawl4ai import AsyncWebCrawler, BrowserConfig, CrawlerRunConfig, CacheMode
from crawl4ai.content_scraping_strategy import LXMLWebScrapingStrategy
from crawl4ai.deep_crawling import BFSDeepCrawlStrategy
from crawl4ai.deep_crawling.scorers import KeywordRelevanceScorer

from etl_pipeline.config import settings
from etl_pipeline.models.schema import PageMetadata

logger = structlog.get_logger(__name__)


@dataclass
class DiscoveredPage:
    """Represents a page discovered during crawling with relevance scores."""
    url: str
    page_title: str
    markdown: str
    raw_html: str
    admissions_score: float = 0.0
    tuition_score: float = 0.0
    depth: int = 0
    status_code: Optional[str] = None
    scraped_at: Optional[str] = None

    def to_page_metadata(self) -> PageMetadata:
        return PageMetadata(
            url=self.url,
            page_title=self.page_title,
            scraped_at=self.scraped_at,
            status_code=self.status_code,
        )


@dataclass
class DiscoveryResult:
    """Result of page discovery for a university domain."""
    domain: str
    admissions_pages: List[DiscoveredPage] = field(default_factory=list)
    tuition_pages: List[DiscoveredPage] = field(default_factory=list)
    all_pages: List[DiscoveredPage] = field(default_factory=list)
    metadata: List[PageMetadata] = field(default_factory=list)

    @property
    def best_admissions_page(self) -> Optional[DiscoveredPage]:
        return self.admissions_pages[0] if self.admissions_pages else None

    @property
    def best_tuition_page(self) -> Optional[DiscoveredPage]:
        return self.tuition_pages[0] if self.tuition_pages else None


def score_page_by_keywords(url: str, page_title: str, markdown: str, keywords: List[str]) -> float:
    """Score a page's relevance to a set of keywords."""
    text_lower = f"{url} {page_title} {markdown[:2000]}".lower()
    score = 0.0

    for keyword in keywords:
        kw_lower = keyword.lower()
        if kw_lower in url.lower():
            score += 3.0
        if kw_lower in page_title.lower():
            score += 2.0
        count = min(text_lower.count(kw_lower), 10)
        score += count * 0.5

    return score


def classify_page(url: str, page_title: str, markdown: str) -> Tuple[float, float]:
    """Classify a page by computing admissions and tuition relevance scores."""
    admissions_score = score_page_by_keywords(url, page_title, markdown, settings.admissions_keywords)
    tuition_score = score_page_by_keywords(url, page_title, markdown, settings.tuition_keywords)
    return admissions_score, tuition_score


def build_keyword_scorer() -> KeywordRelevanceScorer:
    """Build a scorer that prioritizes admissions/tuition related pages."""
    all_keywords = list(set(settings.admissions_keywords + settings.tuition_keywords))
    return KeywordRelevanceScorer(keywords=all_keywords, weight=0.7)


class PageDiscoverer:
    """Discovers relevant university pages using crawl4ai deep crawling."""

    def __init__(self):
        self.browser_config = BrowserConfig(
            headless=True,
            verbose=False,
            text_mode=True,
        )

    async def discover(self, domain: str) -> DiscoveryResult:
        """
        Discover relevant pages from a university domain.
        Uses BFSDeepCrawlStrategy with keyword scoring to prioritize relevant pages.
        After crawling, pages are classified into admissions and tuition categories.
        """
        if not domain.startswith(("http://", "https://")):
            domain = f"https://{domain}"

        keyword_scorer = build_keyword_scorer()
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

        result = DiscoveryResult(domain=domain)
        scraped_at = datetime.now(timezone.utc).isoformat()

        # Step 1: Perform the deep crawl
        with logfire.span("crawl4ai_deep_crawl", domain=domain, max_depth=settings.max_crawl_depth) as crawl_span:
            async with AsyncWebCrawler(config=self.browser_config) as crawler:
                crawl_results = await crawler.arun(domain, config=run_config)

            raw_count = 0
            if isinstance(crawl_results, list):
                raw_count = len(crawl_results)
                for page_result in crawl_results:
                    page = self._parse_crawl_result(page_result, scraped_at)
                    if page:
                        result.all_pages.append(page)
            elif crawl_results is not None:
                raw_count = 1
                page = self._parse_crawl_result(crawl_results, scraped_at)
                if page:
                    result.all_pages.append(page)

            crawl_span.set_attributes({
                "raw_pages": raw_count,
                "parsed_pages": len(result.all_pages),
            })
            logger.info("crawl_complete", domain=domain, raw_pages=raw_count,
                        parsed_pages=len(result.all_pages))

        # Step 2: Classify all discovered pages
        with logfire.span("classify_pages", domain=domain, pages=len(result.all_pages)) as classify_span:
            for page in result.all_pages:
                admissions_score, tuition_score = classify_page(
                    page.url, page.page_title, page.markdown
                )
                page.admissions_score = admissions_score
                page.tuition_score = tuition_score

            # Sort and select top pages for each category
            result.admissions_pages = sorted(
                [p for p in result.all_pages if p.admissions_score > 0],
                key=lambda p: p.admissions_score,
                reverse=True,
            )[:3]

            result.tuition_pages = sorted(
                [p for p in result.all_pages if p.tuition_score > 0],
                key=lambda p: p.tuition_score,
                reverse=True,
            )[:3]

            classify_span.set_attributes({
                "admissions_pages": len(result.admissions_pages),
                "tuition_pages": len(result.tuition_pages),
                "admissions_urls": [p.url for p in result.admissions_pages],
                "tuition_urls": [p.url for p in result.tuition_pages],
            })

        # Step 3: Build metadata
        for page in result.all_pages:
            result.metadata.append(page.to_page_metadata())

        logger.info("discovery_finished", domain=domain,
                    total_pages=len(result.all_pages),
                    admissions_pages=len(result.admissions_pages),
                    tuition_pages=len(result.tuition_pages),
                    top_admissions=[{"url": p.url, "score": round(p.admissions_score, 1)}
                                    for p in result.admissions_pages],
                    top_tuition=[{"url": p.url, "score": round(p.tuition_score, 1)}
                                 for p in result.tuition_pages])

        return result

    def _parse_crawl_result(self, page_result, scraped_at: str) -> Optional[DiscoveredPage]:
        """Parse a crawl4ai page result into a DiscoveredPage."""
        try:
            url = getattr(page_result, "url", "")
            if not url:
                return None

            markdown = getattr(page_result, "markdown", "")
            if isinstance(markdown, str):
                md_text = markdown
            elif hasattr(markdown, "raw_markdown"):
                md_text = markdown.raw_markdown or ""
            else:
                md_text = str(markdown)

            raw_html = getattr(page_result, "html", "") or ""

            metadata = getattr(page_result, "metadata", {}) or {}
            page_title = ""
            if isinstance(metadata, dict):
                page_title = metadata.get("title", "")
            if not page_title:
                title_match = re.search(r"^#\s+(.+)$", md_text, re.MULTILINE)
                if title_match:
                    page_title = title_match.group(1).strip()

            depth = 0
            if isinstance(metadata, dict):
                depth = metadata.get("depth", 0)

            return DiscoveredPage(
                url=url,
                page_title=page_title,
                markdown=md_text,
                raw_html=raw_html,
                depth=depth,
                status_code=str(getattr(page_result, "status_code", "") or ""),
                scraped_at=scraped_at,
            )
        except Exception as e:
            logger.warning("parse_crawl_result_failed", error=str(e))
            return None
