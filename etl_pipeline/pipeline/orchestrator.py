import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

import logfire
import structlog

from etl_pipeline.config import settings
from etl_pipeline.crawler.discoverer import PageDiscoverer
from etl_pipeline.extractors.base import ExtractionResult
from etl_pipeline.extractors.llm_extractor import LLMExtractor
from etl_pipeline.models.schema import (
    AdmissionDeadline,
    Contact,
    Location,
    Overview,
    PageMetadata,
    TuitionItem,
    UniversityData,
)

logger = structlog.get_logger("etl_pipeline")


class ETLPipeline:
    """Orchestrates the ETL process: Discover -> LLM Extract -> Validate -> Output."""

    def __init__(self, output_dir: Optional[Path] = None):
        self.output_dir = output_dir or settings.output_dir
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.discoverer = PageDiscoverer()
        self.llm_extractor = self._init_llm_extractor()

    def _init_llm_extractor(self) -> Optional[LLMExtractor]:
        if settings.gemini_api_key:
            try:
                return LLMExtractor()
            except ValueError as e:
                logger.warning("llm_extractor_unavailable", error=str(e))
        else:
            logger.info("llm_extraction_disabled", reason="no API key")
        return None

    async def run(self, domain: str) -> UniversityData:
        """Run the full ETL pipeline for a single domain with per-step tracing."""
        logger.info("pipeline_start", domain=domain)

        # --- Step 1: Page Discovery ---
        with logfire.span("discover_pages", domain=domain, max_depth=settings.max_crawl_depth) as discover_span:
            discovery_result = await self.discoverer.discover(domain)
            discover_span.set_attributes({
                "pages_total": len(discovery_result.all_pages),
                "pages_admissions": len(discovery_result.admissions_pages),
                "pages_tuition": len(discovery_result.tuition_pages),
            })
            logger.info(
                "discovery_complete",
                domain=domain,
                total_pages=len(discovery_result.all_pages),
                admissions_pages=len(discovery_result.admissions_pages),
                tuition_pages=len(discovery_result.tuition_pages),
                admissions_urls=[p.url for p in discovery_result.admissions_pages],
                tuition_urls=[p.url for p in discovery_result.tuition_pages],
            )

        # --- Step 2: LLM Extraction (single source of truth for all fields) ---
        with logfire.span("llm_extraction", domain=domain, llm_enabled=self.llm_extractor is not None) as llm_span:
            extraction_result = ExtractionResult()
            if self.llm_extractor:
                # Gather top pages for LLM (admissions + tuition, up to 6)
                llm_pages = []
                seen_urls = set()
                for page in discovery_result.admissions_pages[:3]:
                    if page.url not in seen_urls:
                        llm_pages.append(page)
                        seen_urls.add(page.url)
                for page in discovery_result.tuition_pages[:3]:
                    if page.url not in seen_urls:
                        llm_pages.append(page)
                        seen_urls.add(page.url)
                # Fallback: if no categorized pages, use first 6 discovered pages
                if not llm_pages and discovery_result.all_pages:
                    llm_pages = discovery_result.all_pages[:6]

                llm_span.set_attribute("pages_sent", len(llm_pages))
                llm_span.set_attribute("page_urls", [p.url for p in llm_pages])

                if llm_pages:
                    extraction_result = await self.llm_extractor.extract(llm_pages)

                llm_span.set_attributes({
                    "tuition_items": len(extraction_result.tuition_items),
                    "deadlines": len(extraction_result.admission_deadlines),
                    "has_overview": extraction_result.overview is not None,
                })
                logger.info(
                    "llm_extraction_complete",
                    domain=domain,
                    pages_sent=len(llm_pages),
                    tuition_items=len(extraction_result.tuition_items),
                    deadlines=len(extraction_result.admission_deadlines),
                    overview_details={
                        "name": extraction_result.overview.university_name if extraction_result.overview else None,
                        "city": extraction_result.overview.location.city if extraction_result.overview and extraction_result.overview.location else None,
                        "state": extraction_result.overview.location.state if extraction_result.overview and extraction_result.overview.location else None,
                        "postal_code": extraction_result.overview.location.postal_code if extraction_result.overview and extraction_result.overview.location else None,
                        "phone": extraction_result.overview.contact.phone if extraction_result.overview and extraction_result.overview.contact else None,
                        "email": extraction_result.overview.contact.email if extraction_result.overview and extraction_result.overview.contact else None,
                    } if extraction_result.overview else None,
                    tuition_sample=[{"fee": i.fee_type, "cost": i.cost} for i in extraction_result.tuition_items[:5]],
                    deadline_sample=[{"type": str(d.deadline_type), "date": d.deadline_date, "notes": d.notes} for d in extraction_result.admission_deadlines[:5]],
                )
            else:
                logger.error("llm_extraction_unavailable", domain=domain)
                raise RuntimeError("LLM extractor is not available. Set GEMINI_API_KEY in .env file.")

        # --- Step 3: Validate & Save ---
        with logfire.span("validate_and_save", domain=domain) as save_span:
            university_data = self._build_university_data(
                extraction=extraction_result,
                metadata=discovery_result.metadata,
            )

            # Validate against Pydantic schema
            validated = UniversityData(**university_data.model_dump(exclude_none=False))
            save_span.set_attribute("validation_passed", True)

            self._log_quality_check(domain, validated)
            output_path = self._save_output(domain, validated)
            save_span.set_attributes({
                "output_path": str(output_path),
                "tuition_items": len(validated.tuition_breakdown),
                "deadlines": len(validated.admission_deadlines),
            })

            logger.info(
                "save_complete",
                domain=domain,
                output_path=str(output_path),
                tuition_items=len(validated.tuition_breakdown),
                deadlines=len(validated.admission_deadlines),
                postal_code=validated.overview.location.postal_code if validated.overview and validated.overview.location else None,
                university_name=validated.overview.university_name if validated.overview else None,
            )

        return validated

    def _build_university_data(self, extraction: ExtractionResult, metadata: List[PageMetadata]) -> UniversityData:
        """Build a validated UniversityData from LLM extraction results."""
        overview = None
        if extraction.overview:
            overview = Overview(
                university_name=extraction.overview.university_name,
                location=extraction.overview.location,
                contact=extraction.overview.contact,
            )

        return UniversityData(
            overview=overview,
            tuition_breakdown=[
                TuitionItem(fee_type=item.fee_type, cost=item.cost, currency=item.currency)
                for item in extraction.tuition_items
            ],
            admission_deadlines=[
                AdmissionDeadline(
                    deadline_type=item.deadline_type,
                    deadline_date=item.deadline_date,
                    notes=item.notes,
                )
                for item in extraction.admission_deadlines
            ],
            page_metadata=metadata,
        )

    def _log_quality_check(self, domain: str, data: UniversityData) -> None:
        """Log a quality summary of the extracted data."""
        logger.info("quality_check", domain=domain, data={
            "overview": {
                "has_name": data.overview.university_name is not None if data.overview else False,
                "has_location": data.overview.location is not None if data.overview else False,
                "has_contact": data.overview.contact is not None if data.overview else False,
                "city": data.overview.location.city if data.overview and data.overview.location else None,
                "state": data.overview.location.state if data.overview and data.overview.location else None,
                "postal_code": data.overview.location.postal_code if data.overview and data.overview.location else None,
                "phone": data.overview.contact.phone if data.overview and data.overview.contact else None,
                "email": data.overview.contact.email if data.overview and data.overview.contact else None,
            } if data.overview else None,
            "tuition_count": len(data.tuition_breakdown),
            "deadline_count": len(data.admission_deadlines),
            "page_count": len(data.page_metadata),
        })

    def _save_output(self, domain: str, data: UniversityData) -> Path:
        safe_name = domain.replace("https://", "").replace("http://", "").replace("/", "_").replace(".", "_")
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        filename = f"{safe_name}_{timestamp}.json"
        output_path = self.output_dir / filename

        output_dict = json.loads(data.model_dump_json(exclude_none=False))

        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(output_dict, f, indent=2, ensure_ascii=False)

        logger.info("output_saved", path=str(output_path), domain=domain)
        return output_path


async def run_pipeline(domains: List[str], output_dir: Optional[Path] = None) -> List[UniversityData]:
    pipeline = ETLPipeline(output_dir=output_dir)
    results = []

    for domain in domains:
        try:
            with logfire.span("etl_pipeline_run", domain=domain) as pipeline_span:
                result = await pipeline.run(domain)
                results.append(result)
                pipeline_span.set_attribute("status", "success")
        except Exception as e:
            logger.error("pipeline_failed", domain=domain, error=str(e), exc_info=True)
            logfire.error("pipeline_failed", domain=domain, error=str(e))
            results.append(None)

    return results
