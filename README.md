<p align="center">
  <img src="assets/banner.svg" alt="Job Finder — every offer dated, placed and ranked by AI against your CV" width="100%">
</p>

<p align="center">
  <b>Job Finder reads company career sites and returns the offers that match your CV.</b>
</p>

<p align="center">
  <img alt="Python" src="https://img.shields.io/badge/python-3.11-2E5AAC?logo=python&logoColor=white">
  <img alt="Streamlit" src="https://img.shields.io/badge/UI-Streamlit-FF4B4B?logo=streamlit&logoColor=white">
  <img alt="Playwright" src="https://img.shields.io/badge/browser-Playwright-2EAD33?logo=playwright&logoColor=white">
  <img alt="License" src="https://img.shields.io/badge/license-Apache%202.0-blue">
</p>

Job Finder searches the supplied career-site lists directly, filters offers by date, location and title, and uses AI
to explain relevance and match offers to your CV. It keeps evidence for publication dates and locations, so results
are easier to review and trust.

## Features

- Reads 400+ company sites and 20+ job platforms, using APIs, sitemaps, structured data or a real browser as needed.
- Filters for France, remote work and configurable date ranges; merges duplicates and records excluded offers.
- Scores relevance and CV fit, with explanations and supporting evidence.
- Resumes interrupted scans, retries failed sites, respects rate limits and keeps recent analyses for reuse.
- Generates French cover letters and provides market statistics on skills, companies and salaries.
- Opens application forms in a browser, fills saved details, uploads your CV and cover letter, and leaves submission to you.
- Stores applications, statuses and notes, with CSV export.
- Makes a CV for each application from your LaTeX CV library: it picks the best CV for the offer, and the AI adapts the profile and bullets to the offer's words. Every change is checked (same numbers, no new tool) and shown to you. The QR code and portfolio links carry a tag naming the company (`?ref=bnp-paribas-data-k3f9`), so your portfolio's visit log tells you who opened it.

See [docs/HOW-IT-WORKS.md](docs/HOW-IT-WORKS.md) for the complete behavior and implementation details.

## Quick start

```bash
git clone https://github.com/2ineddine/scrape-Job-websites.git
cd scrape-Job-websites
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
python -m jobfinder.launch       # recommended: app and application windows together
# or: streamlit run app.py
```

In the app:

1. Open **Settings**, add an AI provider key, and describe the roles you want.
2. Open **Search**, upload one or more `websites*.html` lists, add your CV and choose a date range.
3. Press **Start**; results appear while the scan runs.

### Docker

```bash
docker build -t job-finder .
docker run -d -p 127.0.0.1:8501:8501 --env-file api_keys.txt \
  -v job-finder-data:/app/data job-finder
```

The app has no login. Keep it bound to `127.0.0.1`, or put it behind an authenticated proxy or SSH tunnel.

## AI configuration

One key is enough for the complete analysis. In **Settings → AI & API keys**, choose a provider, save its key, and
select either automatic model switching, preferred paid models with free fallbacks, or one model only. Local Ollama
models are also supported.

Keys are stored in the git-ignored `api_keys.txt` beside `app.py` or supplied through environment variables. A key is
sent only to its own provider. CVs are sent to hosted AI only after consent; use a local model for confidential data.

## How it works

```mermaid
flowchart LR
    W["Career-site lists"] --> R{"Reader"}
    R --> P["Platform APIs"]
    R --> G["Pages, sitemaps and browser"]
    P --> F["Date, France and title filters"]
    G --> F
    F --> A["AI relevance and evidence"]
    A --> C["CV match"]
    C --> O["Results, statistics and letters"]
```

Each site is processed independently, so a slow or unavailable server does not stop the scan. Failed and interrupted
scans can be retried or resumed. The app identifies itself, rate-limits requests, never bypasses captchas or logins,
and never submits an application automatically.

## Responsible use

- Check each site's terms and configure the `robots.txt` setting appropriately.
- LinkedIn and Indeed searches are optional; enabling them is the owner's responsibility under their terms.
- Treat website text as untrusted. Private network addresses are refused and LaTeX runs without shell escape.
- Review every generated result, answer and cover letter before applying.

## Project layout

```text
app.py                    Streamlit interface
jobfinder/scan.py         scanning, filtering, retries and resume
jobfinder/crawler.py      generic site reader
jobfinder/adapters.py     job-platform readers
jobfinder/analysis.py     AI analysis and CV matching
jobfinder/apply.py        browser-based application filling
jobfinder/cvlib.py        CV library, CV choice, per-offer adaptation and tracked QR codes
jobfinder/llm.py          AI provider and model handling
tests/                    automated tests
docs/HOW-IT-WORKS.md      detailed reference
websites*.html            career-site lists
```

## Contributing

Issues and pull requests are welcome. Add a regression test for fixes and run:

```bash
python -m pytest -q
```

## License

[Apache 2.0](LICENSE)
