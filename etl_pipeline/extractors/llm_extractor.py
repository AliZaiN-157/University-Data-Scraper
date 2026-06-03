import calendar
import json
import re
from typing import List, Optional

import logfire
import structlog
from google import genai
from google.genai import types

from etl_pipeline.config import settings
from etl_pipeline.crawler.discoverer import DiscoveredPage
from etl_pipeline.extractors.base import BaseExtractor, ExtractionResult
from etl_pipeline.models.schema import (
    AdmissionDeadline,
    Contact,
    DeadlineType,
    Location,
    Overview,
    TuitionItem,
    UniversityData,
)

logger = structlog.get_logger(__name__)


def _build_schema_prompt() -> str:
    """Build the LLM prompt using the actual Pydantic JSON Schema.
    This ensures the prompt always matches the current schema definition exactly."""

    # Generate JSON Schema from the actual Pydantic models (the single source of truth)
    schema_json = json.dumps(UniversityData.model_json_schema(), indent=2)
    deadline_enum_values = [e.value for e in DeadlineType]

    return f"""You are a precise data extraction assistant. Extract structured university information from web page content.

## EXACT OUTPUT SCHEMA
Your output MUST conform to this exact JSON Schema (generated from the Pydantic model). Every field described below MUST appear in your response.

```json
{schema_json}
```

## STRICT RULES — Follow every rule exactly

### RULE 1: EVERY FIELD MUST BE PRESENT
- Every field in the schema above MUST be included in your output JSON.
- If the value is not found in the content, set it to **`null`** (for Optional fields) or an empty array **`[]`** (for list fields like tuition_breakdown, admission_deadlines, page_metadata).
- Do NOT omit any keys under any circumstances. Missing keys will cause validation errors.

### RULE 2: ONLY EXPLICIT INFORMATION — NO HALLUCINATION
- Extract ONLY information that is **explicitly stated** in the provided web page content.
- Do NOT infer, guess, assume, or fabricate any values.
- If you are less than 100% certain about a value, set it to `null`.
- Do NOT use prior knowledge about the university — only use what is in the content provided.

### RULE 3: POSTAL CODE EXTRACTION
- Always scan for the university's 5-digit ZIP/postal code in the physical address.
- Typical format: 5 digits (e.g., 17837, 20008, 21801), sometimes with state prefix "DC 20008".
- Set to `null` ONLY if no postal code is found anywhere in the content.

### RULE 4: DEADLINE TYPES (CRITICAL)
Valid values for deadline_type are EXACTLY one of:
- "Early Decision"
- "Regular Decision"
- "Transfer Admission"

For ANY OTHER deadline type encountered (including but not limited to):
- "Rolling Admission", "Rolling", "Priority Deadline", "Priority"
- "Fall Deadline", "Fall", "Spring Deadline", "Spring"
- "Summer Deadline", "Summer", "International Deadline"
- "Early Action", "Notification Date", "Deposit Deadline"

You MUST:
1. Set **deadline_type** to **`null`**
2. Put the original descriptive label in the **notes** field (e.g., notes: "Rolling Admission")

### RULE 5: DEADLINE DATE FORMAT (CRITICAL)
- Output ALL deadline_date values in **YYYY-MM-DD** format (e.g., "2026-11-15", "2026-01-15", "2026-08-01").
- If the year is not explicitly stated in the content, use **2026** as the default year.
- Normalize abbreviated month names to numbers: "Nov. 1" -> "2026-11-01", "Jan 15" -> "2026-01-15".
- If a date is given as "Month Day, Year" (e.g., "January 15, 2027"), convert to "2027-01-15".
- Examples:
  - "November 15" -> "2026-11-15"
  - "Nov. 1" -> "2026-11-01"
  - "Jan 15, 2025" -> "2025-01-15"
  - "August 1" -> "2026-08-01"
  - "March 15" -> "2026-03-15"
- Do NOT output raw text like "November 15" or "Aug 1" — always convert to YYYY-MM-DD.

### RULE 6: COST NORMALIZATION
- Convert dollar amounts to integers: "$56,000" -> 56000, "$1,234" -> 1234
- Remove commas, dollar signs, and decimal points.
- Default currency to "USD" unless the page explicitly states a different currency.
- Fee types must be descriptive: "Tuition", "Room and Board", "Student Activity Fee", etc.

### RULE 7: OUTPUT FORMAT
- Return ONLY the raw JSON object — no markdown, no code blocks, no backticks, no explanations.
- The response MUST be valid JSON that can be parsed by json.loads().
- Do NOT wrap in ```json ... ``` blocks.

### RULE 8: EMPTY/NULL STRUCTURES
If you cannot extract any meaningful data from the content, return:
{{"overview": null, "tuition_breakdown": [], "admission_deadlines": [], "page_metadata": []}}
Do not use code fences (```) around it — it must be raw JSON.
If you cannot extract any meaningful data from the content, return:
{{"overview": null, "tuition_breakdown": [], "admission_deadlines": [], "page_metadata": []}}
Do not use code fences (```) around it — it must be raw JSON.
"""


SYSTEM_PROMPT = _build_schema_prompt()


class LLMExtractor(BaseExtractor):
    """Extracts structured data from page content using Google Gemini AI."""

    def __init__(self):
        api_key = settings.gemini_api_key
        if not api_key:
            raise ValueError(
                "GEMINI_API_KEY not found in environment. "
                "Set it in .env file or as an environment variable."
            )
        self.client = genai.Client(api_key=api_key)

    async def extract(self, pages: List[DiscoveredPage]) -> ExtractionResult:
        """Extract data from discovered pages using LLM."""
        result = ExtractionResult()

        if not pages:
            logger.debug("llm_no_pages")
            return result

        logger.debug("llm_pages_input", pages=[{"url": p.url, "depth": p.depth,
                      "admissions_score": round(p.admissions_score, 1),
                      "tuition_score": round(p.tuition_score, 1)} for p in pages])

        combined_content = []
        for page in pages:
            content = page.markdown[:15000].strip()
            if content:
                combined_content.append(
                    f"--- Page: {page.url} ---\nTitle: {page.page_title}\n\n{content}"
                )

        if not combined_content:
            logger.debug("llm_no_content")
            return result

        full_content = "\n\n".join(combined_content)

        max_chars = 100000
        if len(full_content) > max_chars:
            full_content = full_content[:max_chars]
            logger.warning("llm_content_truncated", max_chars=max_chars, original_length=len(full_content))

        prompt = f"{SYSTEM_PROMPT}\n\n## WEB PAGE CONTENT TO EXTRACT FROM\n\n{full_content}"

        with logfire.span("gemini_api_call",
                          model=settings.gemini_model,
                          pages_sent=len(pages),
                          chars_sent=len(full_content)) as api_span:
            try:
                # Build config: use response_schema for enforced structured output at the API level
                # This ensures the model returns JSON matching the Pydantic schema
                try:
                    gemini_config = types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=UniversityData,
                        temperature=0.1,
                    )
                except Exception as config_err:
                    # Fallback: response_schema not supported by this model
                    logger.warning("response_schema_not_supported", error=str(config_err))
                    gemini_config = {
                        "response_mime_type": "application/json",
                        "temperature": 0.1,
                    }

                response = self.client.models.generate_content(
                    model=settings.gemini_model,
                    contents=prompt,
                    config=gemini_config,
                )

                # Log response
                response_text = response.text
                api_span.set_attributes({
                    "response_chars": len(response_text),
                    "response_json": response_text[:500] + "..." if len(response_text) > 500 else response_text,
                })

                extracted = self._parse_response(response_text)
                if extracted:
                    llm_result = self._to_extraction_result(extracted)
                    api_span.set_attributes({
                        "tuition_items": len(llm_result.tuition_items),
                        "deadlines": len(llm_result.admission_deadlines),
                        "has_overview": llm_result.overview is not None,
                    })

                    logger.info("llm_extraction_complete",
                               tuition_items=len(llm_result.tuition_items),
                               deadlines=len(llm_result.admission_deadlines),
                               has_overview=llm_result.overview is not None,
                               overview_details={
                                   "name": llm_result.overview.university_name if llm_result.overview else None,
                                   "city": llm_result.overview.location.city if llm_result.overview and llm_result.overview.location else None,
                                   "postal_code": llm_result.overview.location.postal_code if llm_result.overview and llm_result.overview.location else None,
                               } if llm_result.overview else None)

                    result.merge(llm_result)
                else:
                    api_span.set_attribute("parse_failed", True)
                    logger.warning("llm_parse_failed")

            except Exception as e:
                api_span.set_attributes({
                    "error": str(e),
                    "failed": True,
                })
                logger.error("llm_api_failed", error=str(e))

        return result

    @staticmethod
    def _normalize_deadline_date(date_str: Optional[str]) -> Optional[str]:
        """Normalize a deadline date string to YYYY-MM-DD format.

        Handles formats like:
        - "November 15" -> "2026-11-15"
        - "Nov. 1" -> "2026-11-01"
        - "Jan 15, 2025" -> "2025-01-15"
        - "August 1" -> "2026-08-01"
        - "2026-11-15" -> "2026-11-15" (already ISO)
        """
        if not date_str:
            return None

        date_str = date_str.strip()

        # Already in YYYY-MM-DD format
        if re.match(r"^\d{4}-\d{2}-\d{2}$", date_str):
            return date_str

        # Build month name -> number mapping
        month_map = {}
        for i in range(1, 13):
            month_name = calendar.month_name[i]
            month_abbr = calendar.month_abbr[i]
            month_map[month_name.lower()] = i
            month_map[month_abbr.lower()] = i
            month_map[month_abbr.lower().replace(".", "")] = i

        # Pattern 1: "Month Day, Year" (e.g., "January 15, 2025", "Nov. 1, 2026")
        m = re.search(
            r"([A-Za-z]+)\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s*(\d{4})",
            date_str
        )
        if m:
            month_name = m.group(1).lower()
            day = int(m.group(2))
            year = int(m.group(3))
            if month_name in month_map:
                return f"{year:04d}-{month_map[month_name]:02d}-{day:02d}"

        # Pattern 2: "Month Day" without year (e.g., "November 15", "Aug 1")
        m = re.search(
            r"([A-Za-z]+)\.?\s+(\d{1,2})(?:st|nd|rd|th)?",
            date_str
        )
        if m:
            month_name = m.group(1).lower()
            day = int(m.group(2))
            if month_name in month_map:
                return f"2026-{month_map[month_name]:02d}-{day:02d}"

        # Pattern 3: "MM/DD/YYYY" or "M/D/YYYY"
        m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", date_str)
        if m:
            return f"{int(m.group(3)):04d}-{int(m.group(1)):02d}-{int(m.group(2)):02d}"

        # Pattern 4: "MM/DD" without year
        m = re.match(r"^(\d{1,2})/(\d{1,2})$", date_str)
        if m:
            return f"2026-{int(m.group(1)):02d}-{int(m.group(2)):02d}"

        # If parsing failed, log and return as-is
        logger.warning("date_normalize_failed", original=date_str)
        return date_str

    def _parse_response(self, text: str) -> dict | None:
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            # Fallback: try to extract JSON from markdown code blocks
            json_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text)
            if json_match:
                try:
                    return json.loads(json_match.group(1))
                except json.JSONDecodeError:
                    pass
            logger.warning("llm_json_parse_failed", response_snippet=text[:300])
            return None

    def _to_extraction_result(self, data: dict) -> ExtractionResult:
        result = ExtractionResult()

        overview_data = data.get("overview")
        if overview_data and any(v is not None for v in overview_data.values()):
            location = None
            loc_data = overview_data.get("location")
            if loc_data and any(v is not None for v in loc_data.values()):
                location = Location(
                    city=loc_data.get("city"),
                    state=loc_data.get("state"),
                    country=loc_data.get("country"),
                    postal_code=loc_data.get("postal_code"),
                )

            contact = None
            contact_data = overview_data.get("contact")
            if contact_data and any(v is not None for v in contact_data.values()):
                contact = Contact(
                    phone=contact_data.get("phone"),
                    email=contact_data.get("email"),
                )

            result.overview = Overview(
                university_name=overview_data.get("university_name"),
                location=location,
                contact=contact,
            )

        for item_data in data.get("tuition_breakdown", []):
            if item_data.get("fee_type") or item_data.get("cost") is not None:
                result.tuition_items.append(TuitionItem(
                    fee_type=item_data.get("fee_type"),
                    cost=item_data.get("cost"),
                    currency=item_data.get("currency"),
                ))

        for dl_data in data.get("admission_deadlines", []):
            if dl_data.get("deadline_type") or dl_data.get("deadline_date"):
                normalized_date = self._normalize_deadline_date(dl_data.get("deadline_date"))
                result.admission_deadlines.append(AdmissionDeadline(
                    deadline_type=dl_data.get("deadline_type"),
                    deadline_date=normalized_date,
                    notes=dl_data.get("notes"),
                ))

        return result
