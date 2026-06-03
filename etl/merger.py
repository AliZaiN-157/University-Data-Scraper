"""
Result Merger (Layer 4).

Merges per-page extraction results using a null-coalescing strategy:
a non-null value never gets overwritten by null, but a null slot
can be filled by a later result.

Also generates a confidence map for traceability.
"""

from typing import Dict, List, Optional


def merge_results(results: List[dict]) -> dict:
    """
    Merge multiple extraction result dicts using null-coalescing.

    Tuition and admissions results are merged separately, then combined.
    Overview data uses the first non-null result.
    """
    tuition_merged: dict = {}
    admissions_merged: dict = {}
    overview_merged: Optional[dict] = None

    for result in results:
        # Merge tuition data
        tuition_data = result.get("tuition_data")
        if tuition_data:
            for key, value in tuition_data.items():
                if tuition_merged.get(key) is None and value is not None:
                    tuition_merged[key] = value

        # Merge admissions data
        admissions_data = result.get("admissions_data")
        if admissions_data:
            for key, value in admissions_data.items():
                if admissions_merged.get(key) is None and value is not None:
                    admissions_merged[key] = value

        # Merge overview data (first non-null wins)
        overview_data = result.get("overview_data")
        if overview_data and overview_merged is None:
            overview_merged = overview_data

    merged: dict = {
        "tuition": tuition_merged,
        "admissions": admissions_merged,
    }
    if overview_merged:
        merged["overview"] = overview_merged

    return merged


def build_confidence_map(merged: dict) -> Dict[str, str]:
    """
    Build a confidence map indicating which fields were extracted vs missing.

    Returns a flat dict like:
    {
        "tuition.undergrad_tuition_in_state": "extracted",
        "tuition.undergrad_tuition_out_of_state": "missing",
        "admissions.early_decision_deadline": "extracted",
        ...
    }
    """
    confidence: Dict[str, str] = {}

    for section, data in merged.items():
        if isinstance(data, dict):
            for key, value in data.items():
                confidence[f"{section}.{key}"] = "extracted" if value is not None else "missing"
        elif data is not None:
            confidence[section] = "extracted"
        else:
            confidence[section] = "missing"

    return confidence


def build_sources(pages: list) -> List[dict]:
    """
    Build a sources list from classified pages.

    Accepts either ClassifiedPage dataclass objects or dicts.
    """
    sources = []
    for page in pages:
        if isinstance(page, dict):
            url = page.get("url", "")
            page_type = page.get("page_type", "unknown")
        else:
            url = getattr(page, "url", "")
            page_type = getattr(page, "page_type", "unknown")
        if url:
            sources.append({"url": url, "type": page_type})
    return sources
