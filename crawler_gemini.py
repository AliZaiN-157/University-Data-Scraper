"""
University ETL Pipeline
crawl → score → scrape → extract (Gemini) → Pydantic
"""

import asyncio
import json
import logging
import re
from datetime import datetime, timezone
import os
from google import genai
from google.genai import types
from crawl4ai import AsyncWebCrawler, BrowserConfig, CrawlerRunConfig, CacheMode
from crawl4ai.deep_crawling import BestFirstCrawlingStrategy
from crawl4ai.deep_crawling.filters import FilterChain, URLPatternFilter, DomainFilter
from crawl4ai.deep_crawling.scorers import KeywordRelevanceScorer
from crawl4ai.content_scraping_strategy import LXMLWebScrapingStrategy

from output_schema import (
    UniversityData, Overview, Location, Contact,
    TuitionItem, AdmissionDeadline, DeadlineType, PageMetadata
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger(__name__)

# ── Keywords that score URLs high ────────────────────────────────────────────
RELEVANCE_KEYWORDS = [
    "admissions", "admission", "apply", "application",
    "tuition", "cost", "fees", "financial", "aid", "attendance",
    "deadlines", "deadline", "enrollment", "undergraduate",
    # overview keywords — needed for name/location/contact extraction
    "contact", "about", "directory", "address", "location",
]

# ── URL patterns to include ───────────────────────────────────────────────────
INCLUDE_PATTERNS = [
    "*admiss*", "*tuition*", "*cost*", "*fees*", "*financial*",
    "*aid*", "*enroll*", "*apply*", "*deadline*", "*attend*",
    # overview pages
    "*contact*", "*about*", "*directory*",
]

# Pages to always fetch regardless of filter chain (homepage has uni name + location in title/meta)
SEED_PATHS = [""]   # homepage = domain root

# ─────────────────────────────────────────────────────────────────────────────

def build_crawl_config(domain: str) -> CrawlerRunConfig:
    """
    BestFirstCrawlingStrategy:
    - Scores URLs via KeywordRelevanceScorer before fetch → skip irrelevant pages
    - max_depth=2 per assessment
    - URLPatternFilter keeps only admissions/tuition-like URLs
    - DomainFilter stays on-domain (no external links)
    - stream=True → yield results as ready, low latency
    - LXMLWebScrapingStrategy → fastest HTML parser, no JS overhead
    """
    scorer = KeywordRelevanceScorer(
        keywords=RELEVANCE_KEYWORDS,
        weight=0.85,        # high weight = scorer dominates traversal order
    )

    filter_chain = FilterChain([
        DomainFilter(allowed_domains=[domain.replace("https://", "").replace("http://", "").rstrip("/")]),
        URLPatternFilter(patterns=INCLUDE_PATTERNS),
    ])

    strategy = BestFirstCrawlingStrategy(
        max_depth=2,
        include_external=False,
        url_scorer=scorer,
        filter_chain=filter_chain,
        max_pages=20,       # cap pages; we only need ~2-4 relevant ones
    )

    return CrawlerRunConfig(
        deep_crawl_strategy=strategy,
        scraping_strategy=LXMLWebScrapingStrategy(),   # fast, no JS needed
        cache_mode=CacheMode.ENABLED,                  # cache for retries/dev speed
        stream=True,                                   # yield as crawled
        page_timeout=20000,                            # 20s timeout per page
        verbose=False,
    )


def build_browser_config() -> BrowserConfig:
    return BrowserConfig(
        headless=True,
        java_script_enabled=False,   # no JS = faster; toggle True if site needs it
        verbose=False,
    )


# ── LLM extraction via Gemini ────────────────────────────────────────────────

schema_json = json.dumps(UniversityData.model_json_schema(), indent=2)

# No backtick fences inside f-string — use explicit \n concatenation instead
SYSTEM_PROMPT = (
    "You are a university data extraction engine.\n"
    "Extract structured data from the provided university web page markdown.\n"
    "Return ONLY valid JSON strictly matching this Pydantic schema (null for unknown fields):\n\n"
    + schema_json +
    "\n\nRules:\n"
    "- cost must be integer (round if needed), null if unknown\n"
    "- convert deadline_date to YYYY-MM-DD format, null if unparseable\n"
    "- deadline_type must exactly match one of the three enum values or null\n"
    "- Do NOT fabricate values. If unsure, use null.\n"
    "- Return raw JSON only, no markdown fences."
)


def _get_gemini_client() -> genai.Client:
    """Init new google-genai Client. Reads GEMINI_API_KEY from env."""
    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not api_key:
        raise EnvironmentError("GEMINI_API_KEY env var not set")
    return genai.Client(api_key=api_key)

# Module-level lazy singleton
_gemini_client: genai.Client | None = None

def extract_with_llm(markdown_text: str, url: str) -> dict:
    """Single Gemini call per page, returns parsed dict."""
    global _gemini_client
    if _gemini_client is None:
        _gemini_client = _get_gemini_client()

    prompt = f"URL: {url}\n\n--- PAGE CONTENT ---\n{markdown_text[:15000]}"

    response = _gemini_client.models.generate_content(
        model="gemini-3.1-flash-lite",               # best free-tier model; thinking on by default
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            temperature=0.1,                    # low temp → deterministic JSON
            max_output_tokens=2000,
            response_mime_type="application/json",  # native JSON mode, no fence stripping
        ),
    )

    raw = response.text.strip()
    # Defensive strip in case of stray fences
    raw = re.sub(r"^```json\s*|^```\s*|```$", "", raw, flags=re.MULTILINE).strip()
    return json.loads(raw)


def merge_extracted(base: dict, new: dict) -> dict:
    """Merge two extracted dicts; prefer non-null values, extend lists."""
    for key, val in new.items():
        if isinstance(val, list):
            existing = base.get(key, [])
            base[key] = existing + [item for item in val if item not in existing]
        elif val is not None and base.get(key) is None:
            base[key] = val
    return base


def build_university_data(merged: dict, metadata: list[PageMetadata]) -> UniversityData:
    """Map merged dict → UniversityData Pydantic model."""
    overview = Overview(
        university_name=merged.get("university_name"),
        location=Location(
            city=merged.get("city"),
            state=merged.get("state"),
            country=merged.get("country") or "USA",
            postal_code=merged.get("postal_code"),
        ),
        contact=Contact(
            phone=merged.get("phone"),
            email=merged.get("email"),
        ),
    )

    tuition = [
        TuitionItem(
            fee_type=t.get("fee_type"),
            cost=t.get("cost"),
            currency=t.get("currency", "USD"),
        )
        for t in merged.get("tuition_breakdown", [])
    ]

    deadlines = []
    for d in merged.get("admission_deadlines", []):
        dtype = d.get("deadline_type")
        try:
            dtype_enum = DeadlineType(dtype) if dtype else None
        except ValueError:
            dtype_enum = None
        deadlines.append(AdmissionDeadline(
            deadline_type=dtype_enum,
            deadline_date=d.get("deadline_date"),
            notes=d.get("notes"),
        ))

    return UniversityData(
        overview=overview,
        tuition_breakdown=tuition,
        admission_deadlines=deadlines,
        page_metadata=metadata,
    )


async def fetch_single(crawler: AsyncWebCrawler, url: str) -> dict | None:
    """Fetch one URL with no deep crawl strategy — used for seed pages."""
    single_cfg = CrawlerRunConfig(
        scraping_strategy=LXMLWebScrapingStrategy(),
        cache_mode=CacheMode.ENABLED,
        page_timeout=20000,
        verbose=False,
    )
    result = await crawler.arun(url, config=single_cfg)
    if not result.success or not result.markdown:
        log.warning(f"Seed fetch failed: {url}")
        return None
    return result


def extract_meta_overview(result) -> dict:
    """
    Fast regex pass on raw HTML/markdown for name, city, state, phone, email.
    Supplements LLM — catches data in <title>, meta tags, footer — no extra API call.
    """
    text = (result.html or "") + "\n" + (result.markdown or "")
    data: dict = {}

    # University name from page title (e.g. "University of the District of Columbia, Washington, DC")
    title_match = re.search(r"title:\s*(.+?)(?:\||,|\n)", text)
    if title_match:
        data["university_name"] = title_match.group(1).strip()

    # City + state from title pattern "Name, City, ST"
    city_state = re.search(r",\s*([A-Za-z\s]+),\s*([A-Z]{2})\b", result.markdown or "")
    if city_state:
        data["city"] = city_state.group(1).strip()
        data["state"] = city_state.group(2).strip()

    # Phone — (XXX) XXX-XXXX or XXX-XXX-XXXX
    phone = re.search(r"\(?\d{3}\)?[\s\-\.]\d{3}[\s\-\.]\d{4}", text)
    if phone:
        data["phone"] = phone.group(0).strip()

    # Email
    email = re.search(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}", text)
    if email:
        data["email"] = email.group(0).strip()

    return data

# ── Main crawl + extract pipeline ────────────────────────────────────────────

async def crawl_university(domain: str) -> UniversityData:
    log.info(f"Starting crawl: {domain}")

    config = build_crawl_config(domain)
    browser_cfg = build_browser_config()

    merged_data: dict = {}
    page_metadata: list[PageMetadata] = []
    pages_extracted = 0

    async with AsyncWebCrawler(config=browser_cfg) as crawler:

        # ── Step 1: Fetch homepage first (outside filter chain) ───────────────
        # Homepage has: uni name in <title>, city/state in meta-description,
        # footer with phone/address — none of which live on tuition/deadlines pages.
        log.info("Pre-fetching homepage for overview data...")
        home_result = await fetch_single(crawler, domain)
        if home_result:
            page_metadata.append(PageMetadata(
                url=home_result.url,
                page_title=home_result.metadata.get("title"),
                scraped_at=datetime.now(timezone.utc).isoformat(),
                status_code=str(home_result.status_code) if home_result.status_code else None,
            ))
            # Fast regex pass — catches name/city/state from title/meta, no LLM cost
            meta = extract_meta_overview(home_result)
            merged_data = merge_extracted(merged_data, meta)
            log.info(f"  Meta regex extracted: {[k for k, v in meta.items() if v]}")

            # LLM pass on homepage for anything regex missed (email, full address etc.)
            try:
                extracted = extract_with_llm(home_result.markdown, home_result.url)
                merged_data = merge_extracted(merged_data, extracted)
                pages_extracted += 1
                log.info("  ✓ LLM extraction from homepage")
            except Exception as e:
                log.error(f"  LLM failed on homepage: {e}")

        # ── Step 2: Deep crawl for admissions + tuition + contact pages ───────
        async for result in await crawler.arun(domain, config=config):
            if not result.success:
                log.warning(f"Failed: {result.url} — {result.error_message}")
                continue

            score = result.metadata.get("score", 0)
            log.info(f"[score={score:.2f}] Scraped: {result.url}")

            page_metadata.append(PageMetadata(
                url=result.url,
                page_title=result.metadata.get("title"),
                scraped_at=datetime.now(timezone.utc).isoformat(),
                status_code=str(result.status_code) if result.status_code else None,
            ))

            if result.markdown:
                # Cheap regex pass on every page (footers repeat phone/address sitewide)
                meta = extract_meta_overview(result)
                merged_data = merge_extracted(merged_data, meta)

                try:
                    extracted = extract_with_llm(result.markdown, result.url)
                    merged_data = merge_extracted(merged_data, extracted)
                    pages_extracted += 1
                    log.info(f"  ✓ Extracted data from page {pages_extracted}")
                except Exception as e:
                    log.error(f"  LLM extraction failed for {result.url}: {e}")

    log.info(f"Crawl done. Pages extracted: {pages_extracted}")
    return build_university_data(merged_data, page_metadata)


async def crawl_multiple(domains: list[str]) -> dict[str, UniversityData]:
    """Run all domains concurrently."""
    results = await asyncio.gather(
        *[crawl_university(d) for d in domains],
        return_exceptions=True,
    )
    output = {}
    for domain, result in zip(domains, results):
        if isinstance(result, Exception):
            log.error(f"FAILED {domain}: {result}")
        else:
            output[domain] = result
    return output


# ── Entry point ───────────────────────────────────────────────────────────────

async def main():
    universities = [
        # "https://www.udc.edu/",
        "https://www.bucknell.edu/",
        # "https://www.salisbury.edu/",
    ]

    results = await crawl_multiple(universities)

    for domain, data in results.items():
        print(f"\n{'='*60}")
        print(f"DOMAIN: {domain}")
        print('='*60)
        print(data.model_dump_json(indent=2))

        # Save per domain
        safe_name = domain.replace("https://", "").replace("/", "_").strip("_")
        with open(f"output_{safe_name}.json", "w") as f:
            f.write(data.model_dump_json(indent=2))
        log.info(f"Saved output_{safe_name}.json")


if __name__ == "__main__":
    asyncio.run(main())