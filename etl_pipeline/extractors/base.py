from abc import ABC, abstractmethod
from typing import List, Optional

from etl_pipeline.crawler.discoverer import DiscoveredPage
from etl_pipeline.models.schema import (
    AdmissionDeadline,
    Overview,
    TuitionItem,
)


class ExtractionResult:
    """Result of an extraction operation on a set of pages."""
    def __init__(self):
        self.overview: Optional[Overview] = None
        self.tuition_items: List[TuitionItem] = []
        self.admission_deadlines: List[AdmissionDeadline] = []

    def merge(self, other: "ExtractionResult") -> None:
        """Merge another extraction result into this one, preferring non-None values."""
        if other.overview is not None:
            if self.overview is None:
                self.overview = other.overview
            else:
                # Merge fields, preferring non-None
                ov = self.overview
                if other.overview.university_name and not ov.university_name:
                    ov.university_name = other.overview.university_name
                if other.overview.location and not ov.location:
                    ov.location = other.overview.location
                if other.overview.contact and not ov.contact:
                    ov.contact = other.overview.contact

        self.tuition_items.extend(other.tuition_items)
        self.admission_deadlines.extend(other.admission_deadlines)


class BaseExtractor(ABC):
    """Abstract base extractor. Subclasses implement specific extraction strategies."""

    @abstractmethod
    async def extract(self, pages: List[DiscoveredPage]) -> ExtractionResult:
        """Extract data from discovered pages."""
        ...
