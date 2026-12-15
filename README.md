![Rakeeza](docs/images/banner.jpg)

# Rakeeza (ركيزة): AI Governance Assistant for Saudi Non-Profits

**2nd place, TECH5 Hackathon.**

Rakeeza reads a non-profit's documents, finds the evidence for each requirement of the national governance standard, quotes it word for word, checks the quote really exists, and has a second model confirm it proves the requirement. The result is a governance score and a clear list of what is still missing.

## The idea

Saudi non-profits are assessed against the National Center for Non-Profit Sector's governance standard: 275 requirements across three standards (compliance, transparency and disclosure, financial safety), 159 of which can be proven from documents. Preparing for the assessment means digging through scanned PDFs, board minutes, policies and financial statements to find proof for each one.

A chatbot cannot be trusted with this: it can claim a document says something it does not. Rakeeza only accepts evidence it can point to: a file, a page and an exact quote that has been checked.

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

1. **Read:** each PDF page is rendered to an image and transcribed by a vision model; Word and Excel files are parsed directly.
2. **Classify:** the model labels each file as governance, financial or other, so it is only searched for the standards it can prove.
3. **Index:** Arabic text is normalized (diacritics, hamza forms, the definite article, synonyms such as ميزانية and موازنة) and each page is embedded into pgvector.
4. **Retrieve:** for each requirement, the 8 best pages come from two searches, Postgres full-text and vector similarity, fused with Reciprocal Rank Fusion.
5. **Extract:** the model returns evidence as a page number, a verbatim quote and whether it *proves* or only *mentions* the requirement. It finds evidence; it does not decide compliance.
6. **Verify:** code checks every quote against the page text: exact match, or a fuzzy match of 88+ in which every number in the quote also appears on the page. Unverified quotes are dropped.
7. **Judge:** each verified *proves* quote goes to a second model that checks the right entity, the right action, the right document and period, and that every part of the requirement is covered. Anything less is downgraded to *mentions*.
8. **Score:** points follow the guide's weights, and the dashboard shows the score, the evidence and what is still missing.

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

The judge decides whether a quote really proves a requirement, so its model was chosen by measurement. `scripts/judge_bench.py` runs each candidate model several times on hand-written cases (real evidence, weak evidence that only mentions the topic, and real evidence worded differently from the requirement) and reports accuracy and flips between runs.

- `gpt-4.1` scored 40 of 40 with no flips between runs, on 9 synthetic cases, and is the default judge.
- The `strict` mode (default) handled 26 of 27 paraphrased evidence cases correctly; the `balanced` mode accepted some wrong periods and parts, so it is not recommended.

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

Open http://localhost:8000, upload documents and run the evaluation. Each page and each requirement calls OpenAI, so start with small files; `DAILY_BUDGET_USD` caps the spend per day.

**Tests:** need a local Postgres (UTF-8, with pgvector for the search tests):

```bash
pip install -r requirements-dev.txt
TEST_DATABASE_URL=postgresql://postgres@localhost:5432/rakeeza_test pytest
```

Detailed development notes, step by step and in Arabic, are in [backend/README.md](backend/README.md).
