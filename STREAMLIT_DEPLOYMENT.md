# Streamlit Cloud deployment

## Quick start

1. Push this repo to GitHub. `app.py`, `pipeline/`, and `extractors/` must live
   at the repo root.
2. In Streamlit Community Cloud, create a new app and set the main file path to
   `app.py`.
3. Add secrets based on `.env.example`:

   ```toml
   SEC_USER_AGENT = "Your Name your-email@your-domain.com"
   ANTHROPIC_API_KEY = "sk-ant-..."      # optional, Claude fallback/review/insights
   GOOGLE_API_KEY = "..."                # optional, Gemini fallback/review/insights
   ANTHROPIC_MODEL = "claude-sonnet-4-6"
   ANTHROPIC_FALLBACK_MODEL = "claude-haiku-4-5-20251001"
   GOOGLE_GEMINI_MODEL = "gemini-2.5-flash"
   # Optional CLI/env provider override; leave blank for sidebar/all configured:
   # AI_ENABLED_PROVIDERS = "anthropic,gemini"
   AUTO_DISCOVER_LATEST_DATA = "1"
   AI_AUDIT_WEB_SEARCH = "1"
   GOOGLE_ENABLE_SEARCH_GROUNDING = "1"
   # Optional pinned overrides; omit/blank for latest-source discovery:
   # EIA861_YEAR = "2024"
   # EGRID_YEAR = "2023"
   # EGRID_URL = "https://www.epa.gov/system/files/documents/2025-06/egrid2023_data_rev2.xlsx"
   USE_PLAYWRIGHT = "1"
   ```

4. Deploy.

The app runs without AI keys, but AI fallback, AI quality review, and AI insights
will be disabled. When one or both AI keys are configured, the sidebar lets you
manually choose Anthropic only, Gemini only, both, or neither for that run. The
selected provider(s) run fallback extraction, full-table double-checking, audit,
and insights.

## Required vs optional secrets

| Variable | Required? | Why |
|---|---:|---|
| `SEC_USER_AGENT` | Yes | Responsible SEC EDGAR access; include a real contact email. |
| `ANTHROPIC_API_KEY` | Optional | Claude fallback, quality scan, and insights. |
| `GOOGLE_API_KEY` | Optional | Gemini fallback, quality scan, and insights. |
| `AI_ENABLED_PROVIDERS` | Optional | CLI/env override for provider selection, e.g. `gemini` or `anthropic,gemini`. Streamlit uses sidebar checkboxes. |
| `AUTO_DISCOVER_LATEST_DATA` | Optional | Defaults to `1`; discovers latest official EIA/eGRID files from agency pages. |
| `EIA861_YEAR` | Optional | Pin EIA reliability ZIP year for reproducible historical runs. |
| `EGRID_URL` / `EGRID_YEAR` | Optional | Pin EPA eGRID workbook/year for reproducible historical runs. |
| `AI_AUDIT_WEB_SEARCH` | Optional | Defaults to `1`; lets AI quality review/insights corroborate with live web search when supported. |
| `GOOGLE_ENABLE_SEARCH_GROUNDING` | Optional | Defaults to `1`; lets Gemini use Google Search grounding when supported. |
| `CUSTOM_COMPANY_JSON` | Optional | Add custom company identifiers without editing source code. |
| `USE_PLAYWRIGHT` | Optional | Set `0` if headless browser dependencies are unavailable. |

## Troubleshooting `ModuleNotFoundError: No module named '<package>'`

Streamlit only installs Python packages from a `requirements.txt` at the repo
root, next to `app.py`. Confirm that GitHub shows `app.py`, `requirements.txt`,
`pipeline/`, and `extractors/` in the top-level file list.

If Streamlit cached a broken build, use **Manage app -> Reboot app**. If that
still fails, delete and recreate the app to force a clean install.

## Troubleshooting `ModuleNotFoundError: No module named 'pipeline'`

The project is probably nested one folder too deep.

Wrong:

```text
conedproject/
└── utility_pipeline/
    ├── app.py
    ├── pipeline/
    └── extractors/
```

Right:

```text
conedproject/
├── app.py
├── pipeline/
└── extractors/
```

Either flatten the repo or set the Streamlit main file path to the nested
`utility_pipeline/app.py` path.

## Playwright on Streamlit Cloud

`packages.txt` includes the apt packages that headless Chromium needs. If a page
requires JavaScript rendering and Playwright is unavailable, the related scraper
will return a transparent failure instead of fake data.

## Custom companies

For best results, add identifiers through `CUSTOM_COMPANY_JSON` or
`extractors/company_registry.py`:

- SEC CIK
- EIA utility/operator IDs and/or exact `eia_utility_names`
- FERC respondent IDs
- eGRID operator names if the company owns generation
- Foundation EIN or foundation name
- State PUC/DPS/BPU jurisdiction codes

Unknown public companies may auto-resolve a SEC CIK from SEC's public ticker
list, but EIA/FERC/IRS metrics still need the regulated identifiers above.

## Pre-deploy smoke test

```bash
python -m py_compile app.py run.py pipeline/*.py extractors/*.py
python scripts/smoke_test.py
streamlit run app.py
```

Then create a small run and inspect the Excel Evidence, Company Website Evidence,
Benchmark Unit Glossary, and Failures & gaps sheets before distributing the output.
