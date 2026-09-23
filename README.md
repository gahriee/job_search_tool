# AI-Powered Job Search Automation

An automated pipeline for a targeted job search: fetch open roles directly from companies' ATS APIs and major job aggregators (LinkedIn, JobStreet, Indeed, Adzuna, Remotive), filter out anything irrelevant, deduplicate against everything already seen, evaluate functional fit against your own background using AI (OpenRouter, Gemini, Groq, or Claude), and review the results in a local web dashboard.

All state — scraped jobs, full rich job descriptions, AI evaluations, your custom notes and application statuses — is stored locally in SQLite (`data/seen_jobs.sqlite3`); nothing is shared with third parties beyond querying the public job boards and optional AI evaluation API calls.

---

## Features

- **Multi-Source Job Ingestion**:
  - **Company ATS APIs**: Direct integration with Greenhouse, Ashby, Workable, Lever, and SmartRecruiters.
  - **Aggregators**:
    - **LinkedIn PH**: Fast HTTP Guest Search API.
    - **JobStreet PH**: Playwright headless scraper with Cloudflare bypass.
    - **Indeed PH**: Playwright headless search with inline full preview-pane description extraction.
    - **Adzuna & Remotive**: Public search and remote job APIs.
- **Configurable Deterministic Filtering (`filters.yaml`)**:
  - Flexible title regex rules (focused on Junior / Associate / Fresh Graduate engineering roles).
  - Location allowlists (e.g., Metro Manila, Luzon, Remote, hybrid).
  - Core vs. Dealbreaker technology stack filters.
- **Smart Deduplication & Historical Storage (`app/dedup.py`)**:
  - SQLite database in WAL mode with robust busy timeouts.
  - Tracks seen URLs and normalized `(company, title, location)` tuples so repeated crawls only ingest genuinely new postings.
- **Multi-Provider AI Fit Evaluation (`app/ai_evaluate.py`)**:
  - Evaluates functional capability fit (0–100 score, recommendation, genuine gaps, transferable strengths, risk factors).
  - Supports **Free** and paid AI providers:
    - **OpenRouter** (Free models: `google/gemma-4-31b-it:free`, `cohere/north-mini-code:free`, `openrouter/auto`)
    - **Google Gemini** (`gemini-2.5-flash`, `gemini-2.5-flash-lite`)
    - **Groq** (`llama-3.3-70b-versatile`)
    - **Anthropic Claude** (`claude-haiku-4-5`)
- **Local Review Web Dashboard (`web/`)**:
  - Modern Next.js interface with real-time SQLite integration.
  - Formatted job descriptions with preserved line breaks and bullet points.
  - Status management (`Applied`, `Interview`, `Rejected`, `Skipped`, `Silence`, `Archived`) and custom notes.
- **Automated Scheduling**:
  - Windows Task Scheduler batch runner (`run_pipeline.bat`) for recurring background runs (e.g., every 4 hours).

---

## Quick Start

### 1. Installation

```bash
# 1. Clone and install Python dependencies
pip install -r requirements.txt

# 2. Install Playwright browser binaries (for JobStreet & Indeed scrapers)
playwright install chromium

# 3. Set up environment variables
cp .env.example .env
```

### 2. Configure Environment (`.env`)

Add your API keys to `.env` based on your preferred AI provider:

```env
# Choose AI Provider: "openrouter", "gemini", "groq", or "anthropic"
AI_PROVIDER=openrouter

# OpenRouter (Free models available)
OPENROUTER_API_KEY=sk-or-v1-...
OPENROUTER_MODEL=google/gemma-4-31b-it:free

# Google Gemini (Free tier)
GEMINI_API_KEY=AIzaSy...
GEMINI_MODEL=gemini-2.5-flash

# Groq
GROQ_API_KEY=gsk_...
GROQ_MODEL=llama-3.3-70b-versatile

# Anthropic Claude
ANTHROPIC_API_KEY=sk-ant-...
ANTHROPIC_MODEL=claude-haiku-4-5
```

### 3. Create Your Profile (`profile.yaml`)

Create your personal background file from the template (gitignored for privacy):

```bash
cp profile.example.yaml profile.yaml
# Edit profile.yaml with your projects, competencies, and real experience
```

---

## Configuration Files

- **`filters.yaml`**: Define title include/exclude keywords, allowed locations, and tech stack dealbreakers.
- **`aggregators.yaml`**: Configure keyword queries, location targets, and pagination limits for LinkedIn, JobStreet, Indeed, and Adzuna.
- **`companies.yaml`**: Known companies queried directly via their ATS boards.
- **`profile.yaml`**: Your background profile passed to the AI evaluator for functional fit scoring.

---

## Usage

### 1. Ingest & Filter Jobs

```bash
# Fetch from both companies and aggregators
python -m app.main

# Aggregators only
python -m app.main --skip-companies

# Single company debug
python -m app.main --company affirm
```

Output: Appends newly discovered passing jobs to `data/candidates.csv` and stores complete job records in `data/seen_jobs.sqlite3`.

### 2. Re-filter Existing Database (`refilter.py`)

When you update rules in `filters.yaml`, re-run the filters against stored jobs without scraping again:

```bash
python -m app.refilter
```

### 3. AI Evaluation

Score candidates against your `profile.yaml`:

```bash
# Evaluate newly passing unscored jobs
python -m app.ai_evaluate --limit 20

# Re-evaluate jobs whose descriptions were previously missing but are now populated
python -m app.ai_evaluate --re-eval-missing-jds --limit 20

# Force re-evaluation of all jobs
python -m app.ai_evaluate --force --limit 20

# Dry-run without calling AI API
python -m app.ai_evaluate --dry-run
```

Output: Writes fit scores and analysis to SQLite and exports `data/scored_candidates.csv` (sorted by highest match score).

### 4. Launch Web Review Dashboard

```bash
# First time setup
cd web && npm install
cd ..

# Launch review dashboard
npm --prefix web run dev
```

Open [http://localhost:3000](http://localhost:3000) to browse and manage jobs.

---

## Automated Background Scheduling (Cron / Task Scheduler)

A batch runner script [`run_pipeline.bat`](run_pipeline.bat) is provided to run the pipeline automatically.

### Register on Windows Task Scheduler (Every 4 Hours)

```powershell
schtasks /create /tn "JobSearchPipeline" /tr "C:\Users\Gary\Documents\job_search_tool\run_pipeline.bat" /sc hourly /mo 4 /f
```

- **Run immediately:** `schtasks /run /tn "JobSearchPipeline"`
- **View task status:** `schtasks /query /tn "JobSearchPipeline" /fo LIST /v`
- **View execution logs:** Check [`logs/pipeline_cron.log`](logs/pipeline_cron.log)
- **Delete task:** `schtasks /delete /tn "JobSearchPipeline" /f`

---

## Project Structure

```
job_search_tool/
├── app/
│   ├── main.py                  # Orchestrates fetch -> filter -> dedup -> candidates.csv
│   ├── ats_clients.py           # ATS fetchers (Greenhouse, Ashby, Workable, Lever, SmartRecruiters)
│   ├── aggregator_clients.py    # Aggregator clients (LinkedIn PH, JobStreet PH, Indeed PH, Adzuna, Remotive)
│   ├── filters.py               # Evaluates rules from filters.yaml
│   ├── dedup.py                 # SQLite database engine (seen_jobs, job_details, ai_evaluations)
│   ├── ai_evaluate.py           # Stage 2: AI fit evaluation (OpenRouter, Gemini, Groq, Claude)
│   ├── refilter.py              # Re-applies filters to stored jobs without re-fetching
│   ├── inspect_job.py           # CLI tool to inspect stored jobs and filter reasons
│   └── tests/                   # Test suite for ATS, aggregators, filters, and evaluator
├── web/                         # Next.js review dashboard
│   ├── app/                     # React pages, components, and API routes
│   └── lib/                     # Database client (node:sqlite) and formatting helpers
├── data/
│   ├── seen_jobs.sqlite3        # Local SQLite database
│   ├── candidates.csv           # Ingested filtered candidates
│   └── scored_candidates.csv    # AI-evaluated candidates ranked by match score
├── logs/
│   └── pipeline_cron.log        # Automated run logs
├── aggregators.yaml             # Aggregator search queries and locations
├── companies.yaml               # Target companies ATS directory
├── filters.yaml                 # Title, location, and technology filter rules
├── profile.yaml                 # Personal candidate experience profile (gitignored)
├── profile.example.yaml         # Blank template for profile.yaml
├── profile.sample.yaml          # Example filled-in profile
├── run_pipeline.bat             # Batch runner for Windows Task Scheduler
└── requirements.txt             # Python dependencies
```

---

## Running Tests

```bash
python -m pytest app/ -q
python -m app.tests.test_pipeline
python -m app.tests.test_ai_evaluate
```

---

## License

[MIT](LICENSE)
