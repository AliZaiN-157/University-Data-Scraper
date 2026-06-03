"""
Pipeline Orchestrator — wires all 5 layers together.

Flow:
  Domain Input
    → [Layer 1] Crawler + URL Classifier
    → [Layer 2] HTML Cleaner (inside extractor)
    → [Layer 3] Per-Page LLM Extractor
    → [Layer 4] Result Merger
    → [Layer 5] Pydantic Validator + Output Writer
"""

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

import logfire
import structlog

from etl.config import Settings
from etl.crawler import Crawler
from etl.extractor import Extractor
from etl.merger import build_sources, merge_results
from etl.models import UniversityData
from etl.validator import validate_and_build, write_output

logger = structlog.get_logger(__name__)


class ETLPipeline:
    """
    Orchestrates the full ETL pipeline across all 5 layers.
    """

    def __init__(self, output_dir: Optional[Path] = None):
        self.settings = Settings()
        self.output_dir = output_dir or self.settings.output_dir
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.crawler = Crawler()
        self.extractor = self._init_extractor()

    def _init_extractor(self) -> Optional[Extractor]:
        if self.settings.gemini_api_key:
            try:
                return Extractor()
            except ValueError as e:
                logger.warning("extractor_unavailable", error=str(e))
        else:
            logger.info("extraction_disabled", reason="no API key")
        return None

    async def run(self, domain: str) -> UniversityData:
        """Run the full 5-layer pipeline for a single domain."""
        logger.info("pipeline_start", domain=domain)

        # ── Layer 1: Crawler + URL Classifier ──
        with logfire.span("layer1_crawler_classifier", domain=domain) as span1:
            classified_pages = await self.crawler.discover(domain)
            span1.set_attributes({
                "classified_pages": len(classified_pages),
                "types": {t: sum(1 for p in classified_pages if p.page_type == t)
                          for t in ("admissions", "tuition", "both")},
            })
            logger.info(
                "layer1_complete",
                domain=domain,
                classified_pages=len(classified_pages),
                page_types=[p.page_type for p in classified_pages],
                urls=[p.url for p in classified_pages],
            )

        # ── Layer 3: Per-Page LLM Extractor (Layer 2 cleaner runs inside) ──
        with logfire.span("layer3_per_page_extraction", domain=domain) as span3:
            if not self.extractor:
                raise RuntimeError("LLM extractor is not available. Set GEMINI_API_KEY in .env file.")

            extraction_results = self.extractor.extract_all(classified_pages)
            span3.set_attributes({
                "pages_extracted": len(extraction_results),
                "has_tuition": any("tuition_data" in r for r in extraction_results),
                "has_admissions": any("admissions_data" in r for r in extraction_results),
            })
            logger.info(
                "layer3_complete",
                domain=domain,
                pages_extracted=len(extraction_results),
                tuition_pages=sum(1 for r in extraction_results if "tuition_data" in r),
                admissions_pages=sum(1 for r in extraction_results if "admissions_data" in r),
                overview_pages=sum(1 for r in extraction_results if "overview_data" in r),
            )

        # ── Layer 4: Result Merger ──
        with logfire.span("layer4_merger", domain=domain) as span4:
            merged = merge_results(extraction_results)
            # Sources come from classified pages (all attempted), not just extraction results
            sources = build_sources(classified_pages)
            span4.set_attributes({
                "tuition_fields": len(merged.get("tuition", {})),
                "admissions_fields": len(merged.get("admissions", {})),
            })
            logger.info(
                "layer4_complete",
                domain=domain,
                tuition_fields=list(merged.get("tuition", {}).keys()),
                admissions_fields=list(merged.get("admissions", {}).keys()),
            )

        # ── Layer 5: Validator + Output Writer ──
        with logfire.span("layer5_validate_save", domain=domain) as span5:
            scraped_at = datetime.now(timezone.utc).isoformat()
            university_data = validate_and_build(merged, sources, scraped_at)

            output_path = write_output(
                data=university_data,
                merged=merged,
                sources=sources,
                domain=domain,
                output_dir=self.output_dir,
                pages_crawled=len(classified_pages),
                pages_used=len(classified_pages),
            )
            span5.set_attributes({
                "output_path": str(output_path),
                "tuition_items": len(university_data.tuition_breakdown),
                "deadlines": len(university_data.admission_deadlines),
            })
            logger.info(
                "layer5_complete",
                domain=domain,
                output_path=str(output_path),
                tuition_items=len(university_data.tuition_breakdown),
                deadlines=len(university_data.admission_deadlines),
            )

        return university_data


async def run_pipeline(
    domains: List[str],
    output_dir: Optional[Path] = None,
) -> List[Optional[UniversityData]]:
    """
    Run the full pipeline for one or more domains.
    """
    pipeline = ETLPipeline(output_dir=output_dir)
    results: List[Optional[UniversityData]] = []

    for domain in domains:
        try:
            with logfire.span("etl_pipeline_run", domain=domain) as span:
                result = await pipeline.run(domain)
                results.append(result)
                span.set_attribute("status", "success")
        except Exception as e:
            logger.error("pipeline_failed", domain=domain, error=str(e), exc_info=True)
            logfire.error("pipeline_failed", domain=domain, error=str(e))
            results.append(None)

    return results
