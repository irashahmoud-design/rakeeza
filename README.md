![Rakeeza](docs/images/banner.jpg)

# Rakeeza: AI Governance Assistant for Saudi Non-Profits

**2nd place, TECH5 Hackathon.**

Rakeeza reads a non-profit's documents, finds the evidence for each requirement of the national governance standard, quotes it word for word, checks the quote really exists, and has a second model confirm it proves the requirement. The result is a governance score and a clear list of what is still missing.

## The idea

Saudi non-profits are assessed against the National Center for Non-Profit Sector's governance standard: 275 requirements across three standards (compliance, transparency and disclosure, financial safety), 159 of which can be proven from documents. Every finding in Rakeeza points to a file, a page and an exact quote that has been checked.

![Dashboard](docs/images/dashboard.jpg)

## How it works

```mermaid
flowchart LR
    U[Upload files] --> R[Read<br/>vision OCR]
    R --> C[Classify<br/>governance / financial]
    C --> I[Index<br/>Arabic text + embeddings]
    I --> S[Retrieve<br/>hybrid search, RRF]
    S --> E[Extract<br/>LLM quotes the evidence]
    E --> V[Verify<br/>quote is really on the page]
    V --> J[Judge<br/>second LLM: does it prove it?]
    J --> D[Score and dashboard]
```

1. **Read:** vision OCR for PDFs and images; Word and Excel parsed directly.
2. **Classify:** governance, financial or other, which decides the standards a file is searched for.
3. **Index:** Arabic normalization (diacritics, hamza forms, the article, synonyms) and pgvector embeddings.
4. **Retrieve:** top 8 pages per requirement from Postgres full-text and vector search, fused with RRF.
5. **Extract:** structured evidence: page, verbatim quote, and *proves* or *mentions*.
6. **Verify:** each quote is matched against its page (exact, or fuzzy 88+ with every number present); unverified quotes are dropped.
7. **Judge:** a second model checks entity, action, document, period and every part of the requirement; anything less becomes *mentions*.
8. **Score:** weighted by the guide, with the evidence and the gaps on the dashboard.

![Requirements and their status](docs/images/requirements.jpg)

![Evidence with the verified quote highlighted on the page](docs/images/evidence.jpg)

*Screenshots use the built-in sample association and documents.*

## AI engineering in this project

| Technique | Where |
| --- | --- |
| Vision OCR of scanned Arabic PDFs, page by page | `app/reader.py`, `app/transcribe.py` |
| LLM document classification with confidence and review flag | `app/classify.py` |
| Arabic text normalization and synonym expansion for search | `app/textnorm.py` |
| Hybrid retrieval: Postgres full-text + pgvector, Reciprocal Rank Fusion | `app/retrieval.py`, `app/indexer.py` |
| Evidence extraction as structured JSON (page, quote, strength) | `app/evidence.py` |
| Hallucination guard: every quote verified against the source page | `app/verify.py` |
| LLM-as-judge with per-part coverage and strictness modes | `app/judge.py` |
| Judge benchmark to pick the judge model and check stability | `scripts/judge_bench.py`, `scripts/judge_cases.py` |
| Deterministic runs: temperature 0, with fallbacks for reasoning models | `app/llm.py` |
| Cost control: daily OpenAI budget, per-file and per-batch limits | `app/budget.py`, `app/costs.py` |
| Duplicate files detected by content hash before any model call | `app/files.py` |

## Choosing the judge

`scripts/judge_bench.py` runs each candidate model several times on synthetic cases (valid, weak and reworded evidence) and reports accuracy and decision flips.

- `gpt-4.1`: 40 of 40 on 9 cases with no flips; the default judge.
- `strict` mode (default): 26 of 27 reworded cases correct. `balanced` accepted wrong periods and parts.

## Tech stack

| Part | Tools |
| --- | --- |
| AI | OpenAI Responses API (vision, structured output), `text-embedding-3-small` |
| Search | PostgreSQL full-text search, pgvector, RapidFuzz |
| Backend | Python, FastAPI, psycopg |
| Storage | Supabase (Postgres + file storage) |
| Files | pypdfium2, python-docx, openpyxl |
| Hosting | Vercel |
| Testing | pytest on a real Postgres with a stand-in OpenAI client (296 tests) |

## Project structure

```
backend/
├── app/
│   ├── main.py          API and dashboard endpoints
│   ├── reader.py        read files page by page
│   ├── classify.py      classify files
│   ├── indexer.py       embeddings
│   ├── retrieval.py     hybrid search
│   ├── evidence.py      extract evidence
│   ├── verify.py        verify quotes
│   ├── judge.py         second-model judge
│   ├── scoring.py       governance score
│   ├── budget.py        daily cost limit
│   └── guide/           the governance standard (requirements and weights)
├── schema/              database migrations
├── scripts/             setup, evaluation runs, judge benchmark, smoke tests
├── static/index.html    the dashboard
└── tests/
```

## Run it

```bash
cd backend
pip install -r requirements.txt
cp .env.example .env          # Supabase URL and keys, OpenAI key and model
python -m scripts.setup       # create the tables
uvicorn app.main:app --reload
```

`DAILY_BUDGET_USD` caps OpenAI spend per day.

Tests (Postgres with pgvector):

```bash
pip install -r requirements-dev.txt
TEST_DATABASE_URL=postgresql://postgres@localhost:5432/rakeeza_test pytest
```
