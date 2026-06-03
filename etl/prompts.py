"""
All LLM prompt templates used by the ETL pipeline.

Each prompt is a constant string with a {page_text} / {url} / {title} / {snippet} placeholder.
"""

# ──────────────────────────────────────────────
# URL Classifier Prompt (Layer 1)
# ──────────────────────────────────────────────

CLASSIFIER_PROMPT = """\
Given this page metadata, classify it as one of:
  admissions | tuition | both | irrelevant

URL: {url}
Title: {title}
Snippet: {snippet}

Respond with ONLY the label. No explanation.
"""

# ──────────────────────────────────────────────
# Tuition Extraction Prompt (Layer 3)
# ──────────────────────────────────────────────

TUITION_EXTRACTION_PROMPT = """\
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
- All monetary values must be plain numbers (no $ signs, no commas, no decimals)
- If a range is given, use the higher value
- If "resident" appears, treat it as in-state
- If data is not clearly present, return null — do NOT guess or interpolate
- Do not invent or estimate missing values

Page content:
{page_text}
"""

# ──────────────────────────────────────────────
# Admissions Deadlines Extraction Prompt (Layer 3)
# ──────────────────────────────────────────────

ADMISSIONS_EXTRACTION_PROMPT = """\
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
"""

# ──────────────────────────────────────────────
# Overview Extraction Prompt (Layer 3)
# ──────────────────────────────────────────────

OVERVIEW_EXTRACTION_PROMPT = """\
You are extracting university overview and contact information from a webpage.
Return ONLY a JSON object. No explanation, no markdown fences.

Extract these fields:
- university_name: string or null
- city: string or null
- state: string (2-letter abbreviation) or null
- country: string or null
- postal_code: string (5-digit ZIP) or null
- phone: string or null
- email: string or null

Rules:
- Only extract information explicitly stated on this page
- For postal_code, look for a 5-digit ZIP code (e.g., 17837, 20008, 21801)
- If you are not confident about a value, return null
- Never invent or guess

Page content:
{page_text}
"""
