import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import List

from dotenv import load_dotenv

load_dotenv()


@dataclass
class Settings:
    # Crawler settings
    max_crawl_depth: int = 2
    max_pages_per_domain: int = 20
    crawl_timeout_seconds: int = 60

    # LLM settings
    gemini_api_key: str = field(default_factory=lambda: os.getenv("GEMINI_API_KEY", ""))
    gemini_model: str = "gemini-3.1-flash-lite"

    # Page discovery keywords
    admissions_keywords: List[str] = field(default_factory=lambda: [
        "admissions", "admission", "apply", "how to apply",
        "first-year admission", "undergraduate admission",
        "freshman admission", "apply now",
    ])
    tuition_keywords: List[str] = field(default_factory=lambda: [
        "tuition", "cost", "fees", "net price", "tuition and fees",
        "cost of attendance", "financial aid", "tuition cost",
        "undergraduate tuition", "total cost",
    ])

    # URL patterns to prioritize for admissions
    admissions_url_patterns: List[str] = field(default_factory=lambda: [
        "*admission*", "*apply*", "*admissions*",
    ])
    tuition_url_patterns: List[str] = field(default_factory=lambda: [
        "*tuition*", "*cost*", "*net-price*",
        "*tuition-and-fees*", "*cost-of-attendance*",
    ])

    # Output directory
    output_dir: Path = field(default_factory=lambda: Path(__file__).parent.parent / "output")


settings = Settings()
