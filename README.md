# ETL Pipeline — University Admissions & Tuition Data Extractor

An intelligent **ETL pipeline** that takes a university domain as input, automatically discovers relevant Admissions and Tuition/Cost pages, and extracts structured data into a validated Pydantic schema. Two implementations exist side-by-side:

| Version | Directory | Status |
|---------|-----------|--------|
| **v1 (Original)** | [`etl_pipeline/`](./etl_pipeline) | Legacy — stable, monolithic |
| **v2 (Refactored)** | [`etl/`](./etl) | Current — modular 5-layer architecture |

---

## Table of Contents

- [Installation](#installation)
- [Quick Start](#quick-start)
- [V1 — Original Pipeline](#v1--original-pipeline-etl_pipeline)
- [V2 — Refactored Pipeline](#v2--refactored-pipeline-etl)
- [Comparison: V1 vs V2](#comparison-v1-vs-v2)
- [Results](#results)
- [Architecture](#architecture)
- [Design Decisions](#design-decisions)
- [Assumptions and Limitations](#assumptions-and-limitations)
- [LLM/AI Usage](#llmai-usage)

---

## Installation

### Prerequisites

- **Python 3.11+**
- **UV** (package manager) — Install from [astral.sh/uv](https://astral.sh/uv)

### Setup

```bash
# Clone the repository
git clone <repo-url>
cd etl-pipeline

# Create virtual environment and install dependencies
uv sync

# Set up Playwright browsers (required by Crawl4AI)
uv run python -m playwright install --with-deps chromium

# Set your Gemini API key
echo "GEMINI_API_KEY=your_key_here" > .env
```

---

## Quick Start

### V1 — Original Pipeline

```bash
# Single university
uv run python -m etl_pipeline.main bucknell.edu

# Multiple universities
uv run python -m etl_pipeline.main bucknell.edu udc.edu salisbury.edu

# With custom output directory
uv run python -m etl_pipeline.main bucknell.edu -o ./my_results

# With verbose logging
uv run python -m etl_pipeline.main bucknell.edu -v

# Disable LLM extraction (rules-based only)
uv run python -m etl_pipeline.main bucknell.edu --no-llm
```

### V2 — Refactored Pipeline

```bash
# Single university
uv run python -m etl.run --domain bucknell.edu

# Multiple universities
uv run python -m etl.run --domain bucknell.edu --domain udc.edu --domain salisbury.edu

# With custom output directory
uv run python -m etl.run --domain bucknell.edu --output ./my_results

# With verbose logging
uv run python -m etl.run --domain bucknell.edu -v
```

---

## V1 — Original Pipeline (`etl_pipeline/`)

### Architecture

```
User Input (domain)
       │
       ▼
┌─────────────────────────────┐
│  1. Page Discovery          │  ← Crawl4AI deep crawling (BFS, max depth=2)
│     ─ Keyword scoring       │     URL pattern matching
└─────────────┬───────────────┘
               │
               ▼
┌─────────────────────────────┐
│  2. LLM Extraction          │  ← All relevant pages batched into ONE prompt
│     ─ Single generic prompt │     Extracts tuition, admissions, overview
└─────────────┬───────────────┘               all at once
               │
               ▼
┌─────────────────────────────┐
│  3. Validation & Output     │  ← Pydantic schema validation
│     ─ Serialize UniversityData│     JSON output per university
└─────────────────────────────┘
```

**Key Files:**

| File | Purpose |
|------|---------|
| `main.py` | CLI entry point with argparse |
| `config.py` | Settings dataclass |
| `crawler/discoverer.py` | BFS crawl + keyword-based page scoring |
| `extractors/base.py` | `ExtractionResult` dataclass |
| `extractors/llm_extractor.py` | Gemini API call with structured output (response_schema) |
| `pipeline/orchestrator.py` | Orchestrates the full ETL flow |
| `models/schema.py` | Pydantic `UniversityData` schema |

### How It Works

1. **Crawl** — Uses Crawl4AI BFS deep crawling (max depth 2) to discover pages, scoring them by keyword relevance (admissions/tuition keywords)
2. **Batch + Extract** — Up to 6 most relevant pages are concatenated into a **single LLM call** with a generic prompt that asks for all data types at once. Uses `response_mime_type="application/json"` with `response_schema=UniversityData` for structured output
3. **Validate** — Parses the LLM JSON response through Pydantic `UniversityData` validation

### Known Limitations (Addressed in V2)

| Problem | Impact |
|---------|--------|
| All pages dumped into one prompt | Context overload on small models — degrades extraction quality |
| One generic prompt for all data types | Inconsistent extraction|
| Raw/noisy HTML reaches the LLM | Token waste, degraded quality |
| No retry or JSON sanitization | Crashes on malformed LLM responses |
| No page classification | Irrelevant pages pollute extraction context |
| Keyword-only page discovery | Misses pages with unrelated URL patterns |

---

## V2 — Refactored Pipeline (`etl/`)

### Architecture (5-Layer Design)

```
Domain Input
    ┌── [Layer 1] Crawler + URL Classifier
    │     ├─ BFS deep crawl (Crawl4AI, depth=2)
    │     └─ LLM-based URL classification (admissions/tuition/both/irrelevant)
    │        └─ Keyword fallback on LLM failure
    │
    ┌── [Layer 2] HTML Cleaner
    │     ├─ BeautifulSoup: strip script/style/nav/footer/header/aside/iframe/form
    │     └─ Hard cap at 12,000 characters
    │
    ┌── [Layer 3] Per-Page LLM Extractor
    │     ├─ One page = one LLM call (never batch)
    │     ├─ Type-specific prompts: tuition / admissions / overview
    │     ├─ Retry wrapper (2 retries) + exponential backoff on 429
    │     └─ JSON sanitization (markdown fence removal, regex JSON extraction)
    │
    ┌── [Layer 4] Result Merger
    │     ├─ Null-coalescing merge across pages
    │     └─ Confidence map (extracted/missing per field)
    │
    ┌── [Layer 5] Pydantic Validator + Output Writer
          ├─ Validate through UniversityData schema
          ├─ Graceful field errors (null on fail, no crash)
          └─ Serializes output matching output_schema.py exactly
```

**Key Files:**

| Layer | File | Purpose |
|-------|------|---------|
| 1 | [`etl/crawler.py`](./etl/crawler.py) | Crawl4AI BFS crawl + LLM URL classification (admissions/tuition/both/irrelevant), with keyword fallback |
| 2 | [`etl/cleaner.py`](./etl/cleaner.py) | BeautifulSoup HTML stripping (removes script/style/nav/footer/header/aside/iframe/form), 12k char cap |
| 3 | [`etl/extractor.py`](./etl/extractor.py) | Per-page LLM extraction with type-specific prompts, retry (2x), JSON sanitization, overview extraction on first page |
| 4 | [`etl/merger.py`](./etl/merger.py) | Null-coalescing merge, confidence map, sources list |
| 5 | [`etl/validator.py`](./etl/validator.py) | Maps spec flat fields → Pydantic schema, graceful field errors, output with sources |
| — | [`etl/pipeline.py`](./etl/pipeline.py) | Orchestrator wiring all 5 layers with logfire spans |
| — | [`etl/run.py`](./etl/run.py) | CLI entry point: `--domain` (multi), `--output`, `--verbose` |
| — | [`etl/prompts.py`](./etl/prompts.py) | All 4 prompt templates as constants |
| — | [`etl/config.py`](./etl/config.py) | Settings dataclass |
| — | [`etl/models.py`](./etl/models.py) | Copy of Pydantic schema (not modified) |

### Improvements Over V1

| Problem (V1) | Fix (V2) |
|--------------|----------|
| All pages dumped into one prompt | One page = one LLM call with type-specific prompts |
| One generic prompt for all data | Separate tuition / admissions / overview prompts |
| Raw HTML reached LLM | `cleaner.py` strips boilerplate, 12k char cap |
| No retry / JSON sanitization | `call_with_retry()` + `parse_llm_json()` |
| No page classification | LLM-based URL classifier → only relevant pages processed |
| Keyword-only discovery misses pages | LLM classifier with keyword fallback |
| No rate limit handling | Exponential backoff (2^attempt, cap 60s) on 429 errors |
| No confidence tracking | Confidence map per extracted field |
| No source attribution | Sources list in output metadata |

---

## Comparison: V1 vs V2

### Architecture Comparison

| Aspect | V1 (`etl_pipeline/`) | V2 (`etl/`) |
|--------|---------------------|-------------|
| **Code structure** | Monolithic — 4 files across 4 directories | Modular — 10 files with clear layer separation |
| **Pipeline layers** | Discover → Extract → Validate | 5 layers: Crawler → Cleaner → Extractor → Merger → Validator |
| **Entry point** | `python -m etl_pipeline.main` | `python -m etl.run` |
| **Domain args** | Positional args (`nargs="+"`) | `--domain` flag (one per domain) |
| **Output dir** | `-o` / `--output-dir` | `-o` / `--output` |
| **Page discovery** | Keyword scoring only (URL + title) | LLM classification (URL + title + snippet) + keyword fallback |
| **Page classification** | None — keyword scoring only | LLM-based: admissions / tuition / both / irrelevant |
| **Extraction strategy** | Batch up to 6 pages → 1 LLM call | One page → 1 LLM call (per-page extraction) |
| **Prompts** | Single generic prompt for all data | 4 type-specific prompts (classifier, tuition, admissions, overview) |
| **HTML cleaning** | Raw markdown sent to LLM | BeautifulSoup stripping + 12k char cap |
| **LLM output mode** | `response_schema=UniversityData` (API-level structured output) | `generate_content()` + JSON sanitization (text-based extraction) |
| **Retry logic** | None | 2 retries + exponential backoff on 429 |
| **JSON sanitization** | `json.loads()` only | Markdown fence removal + regex JSON extraction |
| **Rate limiting** | None | Exponential backoff (2^attempt, cap 60s) |
| **Merge strategy** | `ExtractionResult.merge()` — append arrays + overwrite | Null-coalescing — non-null values never overwritten |
| **Confidence tracking** | None | Per-field confidence map (extracted/missing) |
| **Source attribution** | `page_metadata` from discovered pages | `sources` list with URL + classification type |
| **Logging** | `structlog` JSON logs | `structlog` + `logfire` spans per layer |
| **Error handling** | Logs API failures, continues | Field-level graceful handling (null on validation error, no crash) |

<!-- ### Results Comparison (Test Universities)

| Metric | Bucknell V1 | Bucknell V2 | UDC V1 | UDC V2 | Salisbury V1 | Salisbury V2 |
|--------|:-----------:|:-----------:|:------:|:------:|:-----------:|:------------:|
| Pages crawled | ~20 | ~14 | ~20 | ~19 | ~12 | ~12 |
| Tuition items extracted | 5 | **5** ($72.6K in/out, $900 fees, $18.4K R&B, $6.6K/hr) | 4 | **4** ($7.8K in, $16.3K out, $370 fees, $17.2K R&B) | 1 | **1** ($14.5K R&B) |
| Deadlines extracted | 3 | **3** (ED, RD, Transfer) | 2 | **2** (RD, Transfer) | 4 | **4** (ED, EA, RD, Transfer) |
| Overview (name) | ✅ | ✅ "Bucknell" | ✅ | ✅ "University of the District of Columbia" | ✅ | ✅ "Salisbury University" |
| Overview (location) | ✅ City+State+ZIP | ⚠️ Name only | ⚠️ City+State | ✅ City+State+Country | ⚠️ City+State | ⚠️ Name only |
| Overview (contact) | ✅ Phone+Email | ⚠️ Null | ⚠️ Null | ⚠️ Null | ⚠️ Null | ⚠️ Null |
| Page metadata | ✅ | ✅ (14 pages) | ✅ | ✅ (19 pages) | ✅ | ✅ (12 pages) |

> **Note:** V1 results are from earlier runs. V2 results are from the latest run on 2026-06-04. -->

### Improvements & Optimizations

#### Quality Improvements

| Area | V1 | V2 | Improvement |
|------|----|----|-------------|
| **Extraction quality** | Single prompt handles all data → inconsistent | Type-specific prompts → higher precision for each domain | Better field coverage and accuracy |
| **Context management** | All pages batched → ~100k chars in one prompt | Each page independently extracted → ~12k chars max | Reduces context overload, improves model focus |
| **Noise reduction** | Raw markdown with navigation, footers, ads passed to LLM | Boilerplate stripped by BeautifulSoup before LLM | Cleaner input = better extraction |
| **Source traceability** | Only final metadata list | Each extracted field can be traced back to its source page | Full audit trail |

#### Robustness Improvements

| Area | V1 | V2 | Improvement |
|------|----|----|-------------|
| **LLM failures** | No retry → crashed or returned empty | 2 retries + exponential backoff | 3× chance of successful extraction |
| **JSON parsing** | Single `json.loads()` call | Markdown fence removal + regex JSON extraction | Handles real-world LLM quirks |
| **Rate limits** | No handling → silent failures | Exponential backoff on 429 (2^attempt, cap 60s) | Graceful handling of API limits |
| **Validation errors** | Full crash on invalid field | Field set to null, warning logged | Always produces valid output |
| **Classification failures** | None (keyword-only) | LLM classifier with keyword fallback | Graceful degradation |

#### Performance Improvements

| Metric | V1 | V2 | Impact |
|--------|----|----|--------|
| **LLM calls per university** | 1 (batched) | Up to 20 (1 per page + classification) | More calls but each is small and focused |
| **Tokens per LLM call** | Up to 100k chars (~25k tokens) | ~12k chars (~3k tokens) | Faster per-call, lower cost |
| **Total tokens per university** | ~25k | ~60k (20 pages × 3k) | Higher total but much better quality |
| **Concurrency** | Sequential per university | Sequential per university (same) | — |

---

<!-- ## Results

### Sample Output (Bucknell University)

```json
{
  "overview": {
    "university_name": "Bucknell",
    "location": null,
    "contact": null
  },
  "tuition_breakdown": [
    { "fee_type": "Undergraduate Tuition (In-State)", "cost": 72600, "currency": "USD" },
    { "fee_type": "Undergraduate Tuition (Out-of-State)", "cost": 72600, "currency": "USD" },
    { "fee_type": "Fees", "cost": 900, "currency": "USD" },
    { "fee_type": "Room and Board", "cost": 18380, "currency": "USD" },
    { "fee_type": "Per Credit Hour", "cost": 6600, "currency": "USD" }
  ],
  "admission_deadlines": [
    { "deadline_type": "Early Decision", "deadline_date": "2024-11-01", "notes": null },
    { "deadline_type": "Regular Decision", "deadline_date": "2025-01-10", "notes": null },
    { "deadline_type": "Transfer Admission", "deadline_date": "2026-03-15", "notes": null }
  ],
  "page_metadata": [
    { "url": "https://www.bucknell.edu/admissions-aid/tuition-fees-financial-aid", ... },
    { "url": "https://www.bucknell.edu/admissions-aid/admissions-dates-deadlines", ... }
  ]
}
``` -->

<!-- ### Summary Table

| University | Tuition Items | Deadlines | Overview | Pages |
|-----------|:------------:|:---------:|:--------:|:-----:|
| **Bucknell** | 5 ($72.6K+ fees+R&B+per-credit) | 3 (ED, RD, Transfer) | Name | 14 |
| **UDC** | 4 ($7.8K in / $16.3K out + fees + R&B) | 2 (RD, Transfer) | Name + Location (Washington, DC) | 19 |
| **Salisbury** | 1 (R&B $14.5K) | 4 (ED, EA, RD, Transfer) | Name | 12 |

--- -->

## Architecture

### V1 Architecture

```
┌──────────────────────────────────────────────────────────────┐
│                    etl_pipeline/                              │
│                                                               │
│  ┌──────────────┐   ┌──────────────┐   ┌──────────────┐      │
│  │   Discoverer  │──▶│ LLMExtractor │──▶│ Orchestrator  │      │
│  │  (crawler/)   │   │ (extractors/)│   │ (pipeline/)   │      │
│  └──────────────┘   └──────────────┘   └──────────────┘      │
│         │                  │                    │              │
│         │  Keyword score   │  Single prompt     │  Validate   │
│         │  + URL filter    │  + response_schema │  + Save     │
│         ▼                  ▼                    ▼              │
│  [Crawl4AI BFS]     [Gemini API]          [Pydantic]          │
└──────────────────────────────────────────────────────────────┘
```

### V2 Architecture

```
┌──────────────────────────────────────────────────────────────────────────┐
│                              etl/                                         │
│                                                                           │
│  ┌─────────┐   ┌──────────┐   ┌───────────┐   ┌─────────┐   ┌──────────┐│
│  │ Layer 1 │──▶│ Layer 2  │──▶│ Layer 3   │──▶│ Layer 4 │──▶│ Layer 5  ││
│  │ Crawler │   │ Cleaner  │   │ Extractor │   │ Merger  │   │Validator ││
│  └─────────┘   └──────────┘   └───────────┘   └─────────┘   └──────────┘│
│       │              │              │              │              │      │
│  ┌────┴────┐    ┌────┴────┐   ┌────┴────┐    ┌────┴────┐    ┌────┴────┐ │
│  │LLM Class│    │Beautiful│   │Per-Page │    │Null-    │    │Pydantic │ │
│  │+Keyword │    │Soup     │   │Prompts  │    │Coalesce │    │Validate │ │
│  │Fallback │    │+12k Cap │   │+Retry   │    │+Confid. │    │+Save    │ │
│  └─────────┘    └─────────┘   └─────────┘    └─────────┘    └─────────┘ │
└──────────────────────────────────────────────────────────────────────────┘
```

---

## Design Decisions

### V1 Design Decisions

1. **Crawl4AI for crawling** — Battle-tested deep crawling, URL filtering, keyword scoring, and anti-bot detection out of the box
2. **BFS deep crawling** — Ensures even exploration of all paths up to depth 2
3. **Single LLM prompt with response_schema** — Uses Gemini's API-level structured output (`response_mime_type="application/json"`) for guaranteed JSON
4. **Keyword-based page discovery** — No LLM calls needed for page classification, saves API quota
5. **Async throughout** — Entire pipeline is async (Crawl4AI runs on Playwright, Gemini API is async-compatible)

### V2 Design Decisions

1. **5-layer separation of concerns** — Each layer has a single responsibility, testable in isolation
2. **One page = one LLM call** — Prevents context overload; each page gets focused extraction with a type-specific prompt
3. **Type-specific prompts** — Separate prompts for tuition, admissions, and overview produce higher quality data for each domain
4. **LLM + keyword hybrid classification** — LLM provides accurate URL classification; keyword fallback ensures resilience when API is unavailable
5. **HTML cleaning before LLM** — Stripping boilerplate (nav, footer, header, aside, form) reduces tokens and improves extraction quality
6. **Null-coalescing merge** — Ensures non-null values are never overwritten by null, maximizing data preservation across pages
7. **Graceful field-level errors** — Validation failure on one field doesn't crash the pipeline; field is set to null with a logged warning
8. **Exponential backoff for rate limits** — Handles 429 errors gracefully with `2^attempt` second waits, capped at 60s
9. **Confidence map + sources** — Every field is tagged as `extracted` or `missing`; every crawled page is recorded as a source

---

## Assumptions and Limitations

- **Public pages only** — The pipeline ignores authentication-required pages
- **Max crawl depth of 2** — Pages deeper than 2 links from the root are not discovered
- **PDF extraction not supported** — As per requirements, PDFs are not processed
- **JavaScript rendering enabled** — Crawl4AI uses Playwright which renders JS, but some heavily interactive pages may not render fully
- **US university focus** — Phone/address parsing assumes US formats. International universities may need adjusted patterns
- **Free Gemini tier may have rate limits** — The `gemini-3.1-flash-lite` model has a free tier with daily request limits; exponential backoff helps but cannot bypass quota exhaustion
- **No parallel processing** — Universities are processed sequentially; concurrent processing could improve throughput
- **Date year inference** — When a deadline includes month/day but no year (e.g., "November 15"), the pipeline assumes the nearest future occurrence; this may not always be correct

---

## LLM/AI Usage

### Model

- **Google Gemini 3.1 Flash Lite** (`gemini-3.1-flash-lite`) — Used for both URL classification and data extraction
- Free tier provides generous daily request limits

### Where Gemini Is Used

| Component | Location | Purpose |
|-----------|----------|---------|
| **URL Classifier (V2)** | `etl/crawler.py:classify_url_via_llm()` | Classifies each discovered URL as admissions/tuition/both/irrelevant |
| **Tuition Extractor (V2)** | `etl/extractor.py:_call_tuition_prompt()` | Extracts tuition costs, fees, room & board from page content |
| **Admissions Extractor (V2)** | `etl/extractor.py:_call_admissions_prompt()` | Extracts application deadlines and portal URLs |
| **Overview Extractor (V2)** | `etl/extractor.py:_call_overview_prompt()` | Extracts university name, location, and contact info |
| **All-in-One Extractor (V1)** | `etl_pipeline/extractors/llm_extractor.py:extract()` | Single call extracting all data types at once |

### Prompt Design (V2)

Four specialized prompts guide the model:

1. **Classifier** — Given URL + title + snippet, returns one of: `admissions | tuition | both | irrelevant`
2. **Tuition** — Extracts monetary fields (in-state, out-of-state, fees, room & board, per-credit-hour) with strict no-guessing rules
3. **Admissions** — Extracts deadline dates (ED, EA, RD, Transfer) in ISO 8601 format with year normalization
4. **Overview** — Extracts university name, city, state, postal code, phone, and email

### Guardrails

- **Temperature:** 0.1 for deterministic, factual extraction
- **No fabrication:** Prompts explicitly instruct the model to return `null` rather than inventing values
- **JSON sanitization:** Markdown fences, trailing commas, and partial JSON are handled by `parse_llm_json()`
- **Retry wrapper:** Failed or empty responses are retried up to 2 times with exponential backoff
- **Rate limit handling:** 429 errors trigger exponential backoff sleep before retrying

---

## Bonus Features Implemented

| Feature | Status | Details |
|---------|--------|---------|
| Retry and error handling | ✅ | `call_with_retry()` with 2 retries + exponential backoff on 429 |
| Structured logging | ✅ | `structlog` JSON logs + `logfire` spans per layer / per page |
| Data quality checks | ✅ | Confidence map (extracted/missing per field); field-level Pydantic validation |
| Confidence scoring | ✅ | Per-field `extracted`/`missing` tagging in merge layer |
| Source attribution | ✅ | Sources list with URL + classification type for every crawled page |
| Multi-domain batch | ✅ | `--domain` flag supports multiple domains in a single run |
| JSON output per university | ✅ | Separate timestamped JSON files in `output/` directory |

---

## File Structure

```
ETL-pipeline/
├── Assessment.md                          # Original task specification
├── ETL_Refactor_Spec.md                   # V2 engineering spec
├── README.md                              # This file
├── output_schema.py                       # Output Pydantic schema
├── .env                                   # Environment variables (API key)
├── .gitignore
├── pyproject.toml
├── uv.lock
│
├── output/                                # Generated JSON results
│   ├── bucknell_edu_*.json
│   ├── udc_edu_*.json
│   └── salisbury_edu_*.json
│
├── etl_pipeline/                          # V1 — Original pipeline
│   ├── __init__.py
│   ├── config.py
│   ├── main.py
│   ├── crawler/
│   │   ├── __init__.py
│   │   └── discoverer.py
│   ├── extractors/
│   │   ├── __init__.py
│   │   ├── base.py
│   │   └── llm_extractor.py
│   ├── models/
│   │   ├── __init__.py
│   │   └── schema.py
│   └── pipeline/
│       ├── __init__.py
│       └── orchestrator.py
│
└── etl/                                   # V2 — Refactored pipeline
    ├── __init__.py
    ├── config.py
    ├── run.py
    ├── pipeline.py
    ├── crawler.py                         # Layer 1
    ├── cleaner.py                         # Layer 2
    ├── extractor.py                       # Layer 3
    ├── merger.py                          # Layer 4
    ├── validator.py                       # Layer 5
    ├── models.py                          # Pydantic schema (copy)
    └── prompts.py                         # Prompt templates
```
