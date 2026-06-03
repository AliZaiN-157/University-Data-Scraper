"""
HTML Cleaner (Layer 2).

Strips boilerplate HTML tags and extracts clean plain text,
capped at 12,000 characters to avoid overloading the LLM.
"""

import re

from bs4 import BeautifulSoup


def clean_page(html: str, max_chars: int = 12_000) -> str:
    """
    Clean raw HTML by removing boilerplate tags and extracting plain text.

    Args:
        html: Raw HTML content of the page.
        max_chars: Maximum number of characters to return (default 12,000).

    Returns:
        Cleaned plain text, truncated to max_chars.
    """
    if not html or not html.strip():
        return ""

    soup = BeautifulSoup(html, "lxml")

    # Remove boilerplate tags
    for tag in soup.find_all(["script", "style", "nav", "footer", "header", "aside", "iframe", "form"]):
        tag.decompose()

    # Extract text with newline separators
    text = soup.get_text(separator="\n", strip=True)

    # Collapse multiple newlines
    text = re.sub(r"\n{3,}", "\n\n", text)

    # Hard cap at max_chars
    if len(text) > max_chars:
        text = text[:max_chars]
        # Try to break at the last complete sentence
        last_period = text.rfind(".")
        if last_period > max_chars * 0.8:
            text = text[: last_period + 1]

    return text.strip()
