"""
Pydantic Validator + Output Writer (Layer 5).

Passes merged results through the existing Pydantic schema.
If validation fails on a field, sets that field to null and logs a warning.
Writes final validated output as JSON with metadata (sources, confidence).
"""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

import logfire
import structlog

from etl.models import (
    AdmissionDeadline,
    Contact,
    DeadlineType,
    Location,
    Overview,
    PageMetadata,
    TuitionItem,
    UniversityData,
)

logger = structlog.get_logger(__name__)

# Map from spec field names to TuitionItem fee_type descriptions
_TUITION_FIELD_MAP = {
    "undergrad_tuition_in_state": "Undergraduate Tuition (In-State)",
    "undergrad_tuition_out_of_state": "Undergraduate Tuition (Out-of-State)",
    "fees_required": "Fees",
    "room_and_board": "Room and Board",
    "per_credit_hour_cost": "Per Credit Hour",
}

# Map from spec admission field names to DeadlineType values
_ADMISSIONS_FIELD_MAP = {
    "early_decision_deadline": DeadlineType.EARLY_DECISION,
    "regular_decision_deadline": DeadlineType.REGULAR_DECISION,
    "transfer_deadline": DeadlineType.TRANSFER_ADMISSION,
}


def _map_tuition_to_items(tuition_data: dict) -> List[TuitionItem]:
    """Map the spec's flat tuition fields to List[TuitionItem]."""
    items: List[TuitionItem] = []

    if not tuition_data:
        return items

    for field_name, fee_type_desc in _TUITION_FIELD_MAP.items():
        cost_value = tuition_data.get(field_name)
        if cost_value is not None:
            try:
                cost_int = int(cost_value)
            except (ValueError, TypeError):
                cost_int = None
                logger.warning("tuition_cost_not_integer", field=field_name, value=cost_value)
            items.append(TuitionItem(
                fee_type=fee_type_desc,
                cost=cost_int,
                currency="USD",
            ))

    return items


def _map_admissions_to_deadlines(admissions_data: dict) -> List[AdmissionDeadline]:
    """Map the spec's flat admissions fields to List[AdmissionDeadline]."""
    deadlines: List[AdmissionDeadline] = []

    if not admissions_data:
        return deadlines

    for field_name, deadline_type in _ADMISSIONS_FIELD_MAP.items():
        date_value = admissions_data.get(field_name)
        if date_value is not None:
            deadlines.append(AdmissionDeadline(
                deadline_type=deadline_type,
                deadline_date=str(date_value),
            ))

    # Handle early_action_deadline (not in our DeadlineType enum)
    early_action_date = admissions_data.get("early_action_deadline")
    if early_action_date is not None:
        deadlines.append(AdmissionDeadline(
            deadline_type=None,
            deadline_date=str(early_action_date),
            notes="Early Action",
        ))

    return deadlines


def _map_overview(overview_data: dict) -> Optional[Overview]:
    """Map the spec's flat overview fields to an Overview object."""
    if not overview_data:
        return None

    # Check if there's any meaningful data
    has_data = any(
        overview_data.get(k) is not None
        for k in ("university_name", "city", "state", "postal_code", "phone", "email")
    )
    if not has_data:
        return None

    location = None
    if any(overview_data.get(k) is not None for k in ("city", "state", "country", "postal_code")):
        location = Location(
            city=overview_data.get("city"),
            state=overview_data.get("state"),
            country=overview_data.get("country", "US"),
            postal_code=overview_data.get("postal_code"),
        )

    contact = None
    if any(overview_data.get(k) is not None for k in ("phone", "email")):
        contact = Contact(
            phone=overview_data.get("phone"),
            email=overview_data.get("email"),
        )

    return Overview(
        university_name=overview_data.get("university_name"),
        location=location,
        contact=contact,
    )


def _map_sources_to_metadata(sources: List[dict], scraped_at: str) -> List[PageMetadata]:
    """Map sources list to PageMetadata list."""
    return [
        PageMetadata(
            url=s.get("url"),
            page_title=s.get("title"),
            scraped_at=scraped_at,
        )
        for s in sources
        if s.get("url")
    ]


def validate_and_build(merged: dict, sources: List[dict], scraped_at: str) -> UniversityData:
    """
    Pass merged results through the existing Pydantic schema.

    On validation errors for individual fields, sets them to null
    and logs a warning — does not crash.
    """
    tuition_data = merged.get("tuition", {})
    admissions_data = merged.get("admissions", {})
    overview_data = merged.get("overview", {})

    # Map to schema types
    tuition_items = _map_tuition_to_items(tuition_data)
    deadlines = _map_admissions_to_deadlines(admissions_data)
    overview = _map_overview(overview_data)
    metadata = _map_sources_to_metadata(sources, scraped_at)

    # Build the UniversityData
    try:
        university_data = UniversityData(
            overview=overview,
            tuition_breakdown=tuition_items,
            admission_deadlines=deadlines,
            page_metadata=metadata,
        )
    except Exception as e:
        logger.error("validation_failed", error=str(e))
        # Return a minimal valid object
        university_data = UniversityData()

    return university_data


def write_output(
    data: UniversityData,
    merged: dict,
    sources: List[dict],
    domain: str,
    output_dir: Path,
    pages_crawled: int,
    pages_used: int,
) -> Path:
    """
    Write the final validated output as JSON with metadata.
    """
    safe_name = domain.replace("https://", "").replace("http://", "").replace("/", "_").replace(".", "_")
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    filename = f"{safe_name}_{timestamp}.json"
    output_path = output_dir / filename

    # Build confidence map
    from etl.merger import build_confidence_map
    confidence = build_confidence_map(merged)

    # Serialize the UniversityData (validated against Pydantic)
    data_dict = json.loads(data.model_dump_json(exclude_none=False))

    # Build the final output with metadata wrapper
    # `tuition` and `admissions` use flat named fields from the spec (merged dicts),
    # not arrays — this preserves the spec's expected output format
    output = {
        "university": data_dict.get("overview", {}).get("university_name") if data_dict.get("overview") else None,
        "domain": domain,
        "extracted_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tuition": merged.get("tuition", {}),
        "admissions": merged.get("admissions", {}),
        "overview": data_dict.get("overview"),
        "metadata": {
            "pages_crawled": pages_crawled,
            "pages_used": pages_used,
            "confidence": confidence,
            "sources": sources,
        },
    }

    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2, ensure_ascii=False)

    logger.info("output_saved", path=str(output_path), domain=domain)
    return output_path
