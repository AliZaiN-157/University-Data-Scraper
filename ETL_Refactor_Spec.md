# ETL Pipeline Refactor — Engineering Spec

## Context

This is a refactor spec for an existing university data ETL pipeline. The pipeline currently:
- Takes a university domain as input
- Crawls pages using **crawl4AI**
- Extracts structured data using **Gemini flash-lite**
- Validates output against a **Pydantic schema**

### Current Problems

1. All crawled page content is dumped into a single prompt → context overload on a small model
2. One generic prompt handles all data types → inconsistent extraction
3. Raw/noisy HTML reaches the LLM → degrades quality
4. No retry or JSON sanitization → crashes on malformed responses
5. No page classification → irrelevant pages pollute the extraction context

---

## Objective

Refactor the pipeline into a modular, robust ETL system. Data extracted must be consistent, validated, and traceable. No values should be fabricated — return `null` when data is not found with confidence.

---

## Architecture Overview

```
Domain Input
    └── [Layer 1] Crawler + URL Classifier
            └── [Layer 2] HTML Cleaner
                    └── [Layer 3] Per-Page LLM Extractor (type-specific prompts)
                            └── [Layer 4] Result Merger
                                    └── [Layer 5] Pydantic Validator + Output Writer
```

---

## Layer 1 — Crawler + URL Classifier

### Behavior

- Start crawl from the root domain only (no hardcoded destination URLs)
- Max crawl depth: **2**
- Skip pages requiring authentication
- Skip PDFs

### URL Classification

After collecting links at depth 1, classify each URL **before** crawling its content. Use a lightweight LLM call on just the URL + page title + first 200 characters of body text.

**Classifier prompt:**

```
Given this page metadata, classify it as one of:
  admissions | tuition | both | irrelevant

URL: {url}
Title: {title}
Snippet: {snippet}

Respond with ONLY the label. No explanation.
```

Only crawl pages classified as `admissions`, `tuition`, or `both`. Discard `irrelevant`.

### Output

A list of typed page objects:

```python
@dataclass
class ClassifiedPage:
    url: str
    page_type: Literal["admissions", "tuition", "both"]
    raw_html: str
```

---

## Layer 2 — HTML Cleaner

### Behavior

Before passing any page content to the LLM, strip all boilerplate using BeautifulSoup:

- Remove tags: `script`, `style`, `nav`, `footer`, `header`, `aside`, `iframe`, `form`
- Extract plain text using `soup.get_text(separator="\n", strip=True)`
- **Hard cap output at 12,000 characters** — truncate beyond this

### Rationale

Gemini flash-lite's extraction quality degrades significantly beyond ~8–10k tokens of noisy text. Stripping boilerplate reduces token count without losing relevant data.

### Interface

```python
def clean_page(html: str) -> str:
    """Returns cleaned plain text, max 12000 chars."""
```

---

## Layer 3 — Per-Page LLM Extractor

### Core Rule

**One page = one LLM call.** Never batch multiple pages into a single prompt.

### Prompt Templates

Use separate, specialized prompts based on `page_type`. Do NOT use a generic prompt.

---

#### Tuition Extraction Prompt

```
You are extracting tuition data from a university webpage.
Return ONLY a JSON object. No explanation, no markdown fences.

Extract these fields:
- undergrad_tuition_in_state: number or null
- undergrad_tuition_out_of_state: number or null
- fees_required: number or null
- room_and_board: number or null
- per_credit_hour_cost: number or null
- academic_year: string in format "YYYY-YYYY" or null

Rules:
- All monetary values must be plain numbers (no $ signs, no commas)
- If a range is given, use the higher value
- If "resident" appears, treat it as in-state
- If data is not clearly present, return null — do NOT guess or interpolate
- Do not invent or estimate missing values

Page content:
{page_text}
```

---

#### Admissions Deadlines Extraction Prompt

```
You are extracting admissions deadline data from a university webpage.
Return ONLY a JSON object. No explanation, no markdown fences.

Extract these fields:
- early_decision_deadline: ISO date string (YYYY-MM-DD) or null
- early_action_deadline: ISO date string (YYYY-MM-DD) or null
- regular_decision_deadline: ISO date string (YYYY-MM-DD) or null
- transfer_deadline: ISO date string (YYYY-MM-DD) or null
- application_portal_url: string or null

Rules:
- All dates must be in ISO format: YYYY-MM-DD
- If only month and day are given (no year), assume the nearest future occurrence
- If multiple deadlines exist for the same type (e.g., fall vs spring), extract the fall deadline
- If a date is ambiguous or unclear, return null
- Never invent dates

Page content:
{page_text}
```

---

#### Page Type Routing

| `page_type`  | Prompts to run              |
|--------------|-----------------------------|
| `tuition`    | Tuition prompt only         |
| `admissions` | Admissions prompt only      |
| `both`       | Both prompts, independently |

### Output

```python
@dataclass
class PageExtractionResult:
    url: str
    page_type: str
    tuition_data: dict | None
    admissions_data: dict | None
```

---

## Layer 4 — Result Merger

### Behavior

Multiple pages may return partial results for the same data type. Merge them using a **null-coalescing strategy**: a non-null value never gets overwritten by null, but a null slot can be filled by a later result.

```python
def merge_results(results: list[dict]) -> dict:
    merged = {}
    for result in results:
        for key, value in result.items():
            if merged.get(key) is None and value is not None:
                merged[key] = value
    return merged
```

Run this separately for tuition results and admissions results across all pages.

### Confidence Tagging (Optional but Recommended)

After merging, attach a confidence map:

```python
confidence = {
    key: "extracted" if val is not None else "missing"
    for key, val in merged.items()
}
```

Include this in the final output object as a metadata field.

---

## Layer 5 — Pydantic Validator + Output Writer

### Behavior

- Pass merged results through the existing Pydantic schema
- If validation fails on a field, set that field to `null` and log a warning — do not crash
- Write final validated output as JSON

### Output Format

```json
{
  "university": "Bucknell University",
  "domain": "bucknell.edu",
  "extracted_at": "2025-01-01T00:00:00Z",
  "tuition": { ... },
  "admissions": { ... },
  "metadata": {
    "pages_crawled": 4,
    "pages_used": 2,
    "confidence": {
      "undergrad_tuition_in_state": "extracted",
      "early_decision_deadline": "missing"
    },
    "sources": [
      { "url": "https://bucknell.edu/admissions/apply", "type": "admissions" },
      { "url": "https://bucknell.edu/tuition", "type": "tuition" }
    ]
  }
}
```

---

## Error Handling

### JSON Sanitization

Wrap every LLM call. The model may return markdown fences or partial JSON:

```python
import json, re

def parse_llm_json(text: str) -> dict:
    text = re.sub(r"```json|```", "", text).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {}
```

### Retry Logic

Retry failed or empty LLM responses up to **2 times** before returning an empty dict:

```python
def call_with_retry(prompt: str, max_retries: int = 2) -> dict:
    for attempt in range(max_retries):
        response = gemini_call(prompt)
        result = parse_llm_json(response)
        if result:
            return result
    return {}
```

### Request-Level Errors

- HTTP errors during crawl: log and skip the page, do not crash
- Pydantic validation error on a field: set field to `null`, log warning, continue
- All errors must be logged with `url`, `error type`, and `message`

---

## Logging

Use Python's `logging` module (not `print`). Log the following events:

| Event | Level |
|---|---|
| Page classified as irrelevant and skipped | DEBUG |
| Page crawl started / completed | INFO |
| LLM call made (url, type) | INFO |
| LLM returned empty/unparseable JSON | WARNING |
| Retry attempt | WARNING |
| Field set to null due to validation error | WARNING |
| Final output written | INFO |

---

## File Structure

```
etl/
├── crawler.py          # crawl4AI integration + URL classifier
├── cleaner.py          # HTML stripping + text truncation
├── extractor.py        # Per-page LLM extraction with type-specific prompts
├── merger.py           # Null-coalescing merge + confidence tagging
├── validator.py        # Pydantic validation + output writer
├── models.py           # Pydantic schema (existing, do not modify)
├── prompts.py          # All prompt templates as constants
├── pipeline.py         # Orchestrator — wires all layers together
└── run.py              # CLI entry point: accepts domain as argument
```

---

## CLI Interface

```bash
# Single university
python run.py --domain bucknell.edu

# Multiple universities
python run.py --domain bucknell.edu --domain udc.edu --domain salisbury.edu

# Output directory
python run.py --domain bucknell.edu --output ./results
```

---

## Constraints

- Do not hardcode any destination URLs
- Do not fabricate or estimate values — use `null`
- Max crawl depth is 2
- Do not modify the existing Pydantic schema in `models.py`
- Gemini model: `gemini-1.5-flash` (or the model already configured)
- All LLM calls must go through the retry wrapper

---

## Acceptance Criteria

- [ ] Running against `bucknell.edu`, `udc.edu`, and `salisbury.edu` produces valid JSON output for each
- [ ] Pydantic validation passes for all outputs
- [ ] No values are fabricated — missing data is `null`
- [ ] Each output includes a `sources` list of pages used
- [ ] All errors are logged, not swallowed silently
- [ ] A `README.md` is included with setup and run instructions
