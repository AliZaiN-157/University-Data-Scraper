# ETL Pipeline — University Admissions & Tuition Data Extractor

An intelligent ETL pipeline that takes a university domain as input, automatically discovers relevant Admissions and Tuition/Cost pages, and extracts structured data using a hybrid rules-based + LLM approach.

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

# Set your Gemini API key (optional — needed for LLM extraction)
echo "GEMINI_API_KEY=your_key_here" > .env
```

## Usage

### Single University

```bash
uv run python -m etl_pipeline.main bucknell.edu
```

### Multiple Universities

```bash
uv run python -m etl_pipeline.main bucknell.edu udc.edu salisbury.edu
```

### Options

| Flag | Description |
|------|-------------|
| `-o, --output-dir PATH` | Custom output directory (default: `./output/`) |
| `-v, --verbose` | Enable debug logging |
| `--no-llm` | Disable LLM extraction (rules-based only) |

### Examples

```bash
# Run with verbose logging and custom output directory
uv run python -m etl_pipeline.main bucknell.edu -v -o ./my_results

# Run without LLM (rules-based extraction only)
uv run python -m etl_pipeline.main salisbury.edu --no-llm
```

## Output

Results are saved as JSON files in the output directory (default: `./output/`). Each file contains a `UniversityData` object that follows the Pydantic schema:

```json
{
  "overview": {
    "university_name": "Bucknell University",
    "location": { "city": "Lewisburg", "state": "PA", ... },
    "contact": { "phone": "...", "email": "..." }
  },
  "tuition_breakdown": [
    { "fee_type": "Tuition", "cost": 56000, "currency": "USD" },
    { "fee_type": "Room and Board", "cost": 15000, "currency": "USD" }
  ],
  "admission_deadlines": [
    { "deadline_type": "Early Decision", "deadline_date": "November 15", "notes": "..." },
    { "deadline_type": "Regular Decision", "deadline_date": "January 15", "notes": "..." }
  ],
  "page_metadata": [
    { "url": "https://www.bucknell.edu/admissions", "page_title": "...", ... }
  ]
}
```

Old Pipeline ( etl_pipeline/ )
// bash
# Single university
uv run python -m etl_pipeline.main bucknell.edu
 
# Multiple universities
uv run python -m etl_pipeline.main bucknell.edu udc.edu salisbury.edu
 
# With custom output directory
uv run python -m etl_pipeline.main bucknell.edu -o ./my_results
 
# With verbose logging
uv run python -m etl_pipeline.main bucknell.edu -v
New Refactored Pipeline ( etl/ )
// bash
# Single university
uv run python -m etl.run --domain bucknell.edu
 
# Multiple universities (--domain per university)
uv run python -m etl.run --domain bucknell.edu --domain udc.edu --domain salisbury.edu
 
# With custom output directory
uv run python -m etl.run --domain bucknell.edu --output ./my_results
 
# With verbose logging
uv run python -m etl.run --domain bucknell.edu -v
Key Differences
┌────────────────────┬──────────────────────────────┬────────────────────────────────────────────────────┐
│ Aspect             │ Old (etl_pipeline)           │ New (etl)                                          │
├────────────────────┼──────────────────────────────┼────────────────────────────────────────────────────┤
│ Domains            │ Positional args              │ --domain flag (one per university)                 │
│ Output dir         │ -o / --output-dir            │ -o / --output                                      │
│ Extraction         │ Batched pages → one LLM call │ One page → one LLM call (per-page)                 │
│ URL classification │ Keyword-based                │ LLM-based (admissions/tuition/both/irrelevant)     │
│ HTML cleaning      │ Raw markdown sent to LLM     │ cleaner.py strips boilerplate, 12k cap             │
│ Retry              │ None                         │ 2 retries + JSON sanitization                      │
│ Output format      │ Array-based                  │ Flat named fields + metadata (sources, confidence) 

## Architecture

```
User Input (domain)
       │
       ▼
┌─────────────────────────────┐
│  1. Page Discovery          │  ← Crawl4AI deep crawling (max depth=2)
│     ─ Auto-find admissions  │     BFS strategy + keyword scoring
│     ─ Auto-find tuition     │     URL pattern filtering
└─────────────┬───────────────┘
               │
               ▼ (discovered pages)
┌─────────────────────────────┐
│  2. Rules-Based Extraction  │  ← BeautifulSoup + regex
│     ─ Tuition tables        │     CSS selectors for structured data
│     ─ Contact/location      │     Pattern matching for contact info
└─────────────┬───────────────┘
               │
               ▼ (partial data)
┌─────────────────────────────┐
│  3. LLM Extraction          │  ← Google Gemini AI
│     ─ Unstructured text     │     Fills gaps from rules-based pass
│     ─ Overview data         │     Pydantic-schema-guided extraction
└─────────────┬───────────────┘
               │
               ▼ (merged data)
┌─────────────────────────────┐
│  4. Validation & Output     │  ← Pydantic schema validation
│     ─ Merge results         │     JSON output per university
│     ─ Schema validation     │     Source metadata included
└─────────────────────────────┘
```

### Key Components

- **`crawler/discoverer.py`** — Uses Crawl4AI's deep crawling (BFS strategy, max depth 2) to discover pages, scoring them by keyword relevance to admissions and tuition topics.
- **`extractors/rules_extractor.py`** — Extracts structured data (tuition tables, deadlines, contact info) using HTML parsing with BeautifulSoup and regex patterns.
- **`extractors/llm_extractor.py`** — Uses Google Gemini AI to extract data from unstructured text, filling gaps that rules-based approaches miss.
- **`pipeline/orchestrator.py`** — Orchestrates the entire ETL flow: discover → extract → merge → validate → output.
- **`models/schema.py`** — Pydantic models defining the output schema.

## Design Decisions

1. **Crawl4AI for crawling** — Chosen over building custom crawlers because it provides battle-tested deep crawling, URL filtering, keyword scoring, and anti-bot detection out of the box.
2. **BFS deep crawling** — Breadth-first search ensures we explore all paths up to depth 2 evenly, maximizing coverage for page discovery.
3. **Hybrid extraction** — Rules-based extraction handles structured data (tuition tables, deadline lists) with precision, while LLM extraction handles unstructured text (overviews, descriptions) with flexibility.
4. **Merge strategy** — Rules-based results take priority for structured data (tables are more reliable), while LLM results fill gaps and handle unstructured fields like overviews.
5. **Async throughout** — Entire pipeline is async (Crawl4AI runs on Playwright async, Gemini API calls are async-compatible) for future batch processing support.

## Assumptions and Limitations

- **Public pages only** — The pipeline ignores authentication-required pages.
- **Max crawl depth of 2** — Pages deeper than 2 links from the root are not discovered.
- **PDF extraction not supported** — As per requirements, PDFs are not processed.
- **JavaScript rendering is optional** — Crawl4AI uses Playwright which renders JS, but some heavily interactive pages may not render fully.
- **US university focus** — Phone/address parsing assumes US formats. International universities may need adjusted patterns.
- **Free Gemini tier may have rate limits** — Large batch runs may hit API rate limits.

## LLM/AI Usage

- **Google Gemini AI** (via `google-genai` SDK) is used for the LLM extraction step.
- The LLM receives cleaned page markdown content and a structured prompt asking it to extract data matching the `UniversityData` schema.
- Temperature is set to 0.1 for deterministic, factual extraction.
- The LLM is explicitly instructed to return `null` for missing data rather than fabricating values.
- LLM extraction is optional — the pipeline works without it (rules-based only), though with reduced coverage.

## Bonus Features Ready

The architecture supports these bonus features with minimal changes:

| Feature | Slot |
|---------|------|
| Automated tests | `tests/` directory ready with `pytest` |
| Retry & error handling | Built into Crawl4AI + Python's `tenacity` compatible |
| Structured logging | `structlog`-compatible logging setup |
| Data quality checks | `quality/` module slot available |
| Confidence scoring | Can be added to `ExtractionResult` per field |
| Batch processing | CLI accepts `nargs="+"` domains; async architecture supports concurrent runs |

## License

MIT
