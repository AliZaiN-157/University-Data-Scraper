"""
Per-Page LLM Extractor (Layer 3).

One page = one LLM call. Uses type-specific prompts based on page_type.
Includes retry logic (up to 2 retries) and JSON sanitization.
"""

import json
import re
import time
from typing import List, Optional

import logfire
import structlog
from google import genai

from etl.config import Settings
from etl.cleaner import clean_page
from etl.crawler import ClassifiedPage
from etl.prompts import (
    ADMISSIONS_EXTRACTION_PROMPT,
    OVERVIEW_EXTRACTION_PROMPT,
    TUITION_EXTRACTION_PROMPT,
)

logger = structlog.get_logger(__name__)


# Default backoff: wait 2^attempt seconds, cap at 60s
_BACKOFF_BASE = 2.0
_BACKOFF_CAP = 60.0


def _is_rate_limited(error: Exception) -> bool:
    """Check if an exception is a 429 rate limit error."""
    msg = str(error).lower()
    return "429" in msg or "resource_exhausted" in msg or "rate_limit" in msg or "quota exceeded" in msg


def _backoff_sleep(attempt: int, max_cap: float = _BACKOFF_CAP, base: float = _BACKOFF_BASE) -> None:
    """Sleep with exponential backoff: base^attempt, capped at max_cap seconds."""
    wait = min(base ** attempt, max_cap)
    logger.info("rate_limit_backoff", attempt=attempt, wait_seconds=wait)
    time.sleep(wait)


def parse_llm_json(text: str) -> dict:
    """
    Sanitize and parse JSON from an LLM response.

    Handles markdown fences, trailing commas, and other common issues.
    Returns an empty dict on failure.
    """
    if not text:
        return {}

    # Remove markdown fences
    text = re.sub(r"```json\s*", "", text)
    text = re.sub(r"```\s*", "", text)
    text = text.strip()

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # Try to find a JSON object in the text
    json_match = re.search(r"\{[\s\S]*\}", text)
    if json_match:
        try:
            return json.loads(json_match.group(0))
        except json.JSONDecodeError:
            pass

    logger.warning("llm_json_parse_failed", snippet=text[:200])
    return {}


def call_with_retry(client, model: str, prompt: str, max_retries: int = 2) -> dict:
    """
    Call the Gemini API with retry logic and exponential backoff.

    Retries up to max_retries times if:
    - response is empty or unparseable
    - rate limited (429) — waits with exponential backoff

    Returns an empty dict if all retries fail.
    """
    for attempt in range(max_retries):
        try:
            response = client.models.generate_content(
                model=model,
                contents=prompt,
            )
            result = parse_llm_json(response.text)
            if result:
                return result

            logger.warning("llm_retry_empty", attempt=attempt + 1, max_retries=max_retries)
        except Exception as e:
            if _is_rate_limited(e):
                _backoff_sleep(attempt + 1)
            else:
                logger.warning("llm_retry_error", attempt=attempt + 1, max_retries=max_retries, error=str(e))

    logger.warning("llm_all_retries_exhausted")
    return {}


class Extractor:
    """
    Per-page LLM extractor.

    For each page, runs the appropriate prompt(s) based on page_type:
    - "tuition" → tuition prompt
    - "admissions" → admissions prompt
    - "both" → tuition + admissions + overview prompts
    """

    def __init__(self):
        settings = Settings()
        if not settings.gemini_api_key:
            raise ValueError("GEMINI_API_KEY not found in environment")
        self.client = genai.Client(api_key=settings.gemini_api_key)
        self.model = settings.gemini_model

    def extract_all(self, pages: List[ClassifiedPage]) -> List[dict]:
        """
        Extract data from all classified pages.

        Returns a list of extraction result dicts, one per page.
        """
        results: List[dict] = []
        has_overview_extracted = False

        for page in pages:
            with logfire.span("llm_extract_page", url=page.url, page_type=page.page_type) as span:
                # Always extract overview on the first available page if not already done
                needs_overview = not has_overview_extracted or page.page_type == "both"
                result = self._extract_single(page, extract_overview=needs_overview)
                if needs_overview and "overview_data" in result:
                    has_overview_extracted = True

                span.set_attributes({
                    "tuition_found": "tuition_data" in result,
                    "admissions_found": "admissions_data" in result,
                    "overview_found": "overview_data" in result,
                })
                if result:
                    results.append({
                        "url": page.url,
                        "page_type": page.page_type,
                        **result,
                    })

                logger.info(
                    "llm_extraction_complete",
                    url=page.url,
                    page_type=page.page_type,
                    has_tuition="tuition_data" in result,
                    has_admissions="admissions_data" in result,
                    has_overview="overview_data" in result,
                )

        return results

    def _extract_single(self, page: ClassifiedPage, extract_overview: bool = False) -> dict:
        """Extract data from a single classified page."""
        result: dict = {}

        # Clean the HTML
        cleaned_text = clean_page(page.raw_html)
        if not cleaned_text:
            logger.debug("page_no_content_after_clean", url=page.url)
            return result

        # Route to appropriate prompt(s) based on page_type
        if page.page_type in ("tuition", "both"):
            tuition_result = self._call_tuition_prompt(cleaned_text)
            if tuition_result:
                result["tuition_data"] = tuition_result

        if page.page_type in ("admissions", "both"):
            admissions_result = self._call_admissions_prompt(cleaned_text)
            if admissions_result:
                result["admissions_data"] = admissions_result

        # Extract overview on the first available page, or on "both" pages
        if extract_overview:
            overview_result = self._call_overview_prompt(cleaned_text[:8000])
            if overview_result:
                result["overview_data"] = overview_result

        return result

    def _call_tuition_prompt(self, page_text: str) -> dict:
        """Run the tuition extraction prompt."""
        prompt = TUITION_EXTRACTION_PROMPT.format(page_text=page_text)
        return call_with_retry(self.client, self.model, prompt)

    def _call_admissions_prompt(self, page_text: str) -> dict:
        """Run the admissions deadlines extraction prompt."""
        prompt = ADMISSIONS_EXTRACTION_PROMPT.format(page_text=page_text)
        return call_with_retry(self.client, self.model, prompt)

    def _call_overview_prompt(self, page_text: str) -> dict:
        """Run the overview extraction prompt."""
        prompt = OVERVIEW_EXTRACTION_PROMPT.format(page_text=page_text)
        return call_with_retry(self.client, self.model, prompt)
