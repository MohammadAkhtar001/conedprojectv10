# Utility Benchmark Pipeline

A structured-source-first benchmarking tool for US electric and gas utilities,
built for Con Edison's Community Partnerships use case. The app accepts a peer
company list and metric list, collects public data from source-specific
connectors, uses AI only as a second-chance fallback/review layer, and exports an
audit-ready Excel workbook.

## What changed in this deployable version

- Added manual AI provider controls: use Anthropic only, Gemini only, both, or neither for fallback, quality scan, audit, and insights.
- Increased post-compilation double-checking: every successful value is now re-audited even when confidence is high, with deterministic unit/scope/year checks plus optional selected-AI review.
- Added hard-coded Scope 1 carbon sanity checks that flag suspiciously tiny values, such as a major T&D/gas utility returning only ~0.004 M MT CO2e, as likely unit/scope extraction errors requiring CSR/ESG corroboration.
- Added latest-source discovery so EIA Form 861 and EPA eGRID prefer the newest official files available from agency pages, while still allowing pinned `EIA861_YEAR`/`EGRID_URL` overrides for reproducible runs.
- Added EIA utility-name fallback matching for reliability metrics, which fixes cases where stale EIA IDs miss current operating-company rows such as National Grid / Niagara Mohawk / Massachusetts Electric.
- Added CSR/sustainability fallback extraction for `carbon_emissions` so pure T&D/gas distributors can still return fleet/fugitive Scope 1 values when eGRID generation data is not applicable. The CSR connector now checks report PDFs and Excel/CSV ESG data tables.
- Added custom-metric unit inference and AI source-unit inference for metrics that are not in the built-in registry.
- Added metric-specific ranking direction so outage/reliability, emissions, complaints, cost, and safety metrics rank lower-is-better, while giving, investment, satisfaction, renewable-share, and volunteer metrics rank higher-is-better.
- Added a brief Summary sheet to the Excel export.
- Added an Official Website Data tab and Excel Company Website Evidence sheet for company self-reported ESG/CSR/community/foundation pages.
- Updated flag reasons so selected-AI feedback is preserved even when the deterministic confidence check is green/no-concern.
- Added a clean Benchmark Unit Glossary sheet/table so unit text is displayed as analyst-readable reference text instead of raw code-style definitions.
- Added optional Gemini Google Search grounding and AI audit web-search corroboration for fallback extraction, quality review, and insights.
- Fixed the FERC Form 1 connector bug where the extractor called the shared
  `fetch()` helper with the wrong signature.
- Replaced the EIA reliability stub with a real EIA Form 861 ZIP/XLSX parser for
  SAIDI, SAIFI, CAIDI, and customers served.
- Updated EPA eGRID defaults from the older 2022 workbook to configurable
  latest-official discovery with an eGRID2023 Rev. 2 offline fallback.
- Added a `company_resolver.py` layer for custom company lists. It still prefers
  the hand-curated registry, but can also read `CUSTOM_COMPANY_JSON` and
  conservatively resolve SEC CIKs from SEC's public company ticker list.
- Added source hierarchy and verification status fields: `Verified`, `Review`,
  `AI Candidate`, and `Missing`.
- Added an Evidence sheet, Data Dictionary sheet, Source Priority sheet, and
  normalized metrics in the Excel export.
- Preserved and improved the AI functionality: AI is still the second chance
  after structured extractors fail, and it also reviews whether values/gaps make
  sense and generates insights.

## Architecture

```text
Input companies + metrics
        |
        v
Company resolver
  - curated registry
  - CUSTOM_COMPANY_JSON
  - conservative SEC CIK lookup for unknown public companies
        |
        v
Structured extractors, source-specific
  - SEC EDGAR XBRL: revenue
  - FERC Form 1/eForms: transmission miles, rate-base proxy, O&M expense
  - EIA Form 861: SAIDI, SAIFI, CAIDI, customers served
  - EPA eGRID: generation Scope 1 CO2 by operator where applicable
  - ProPublica/IRS 990: foundation grants, assets, grant count
  - J.D. Power / CSR PDFs / official company pages: lower-confidence public disclosures
        |
        v
Validation + evidence model
  - source type
  - verification status
  - source URL
  - page/table/snippet when available
  - attempts log
        |
        v
AI second chance + AI review
  - manual provider selection: Anthropic, Gemini, both, or neither
  - fallback value search only after structured extractors fail
  - deterministic post-compile audit for unit/scope/year/outlier issues
  - selected-AI quality scan over every value/gap, even high-confidence ones
  - executive insights
        |
        v
Streamlit dashboard + Excel workbook
```

## Source hierarchy

The tool deliberately prefers public, regulated, machine-readable sources.

| Rank | Source type | Examples | Typical confidence |
|---:|---|---|---:|
| 1 | Government/regulatory structured source | SEC EDGAR XBRL, EIA Form 861, EPA eGRID, FERC eForms/XBRL | 0.90-0.95 |
| 2 | Government/regulatory filing or PDF | State PSC/DPS/BPU filings, rate cases, reliability reports | 0.80-0.90 |
| 3 | IRS/nonprofit return API | ProPublica Nonprofit Explorer backed by Form 990/990-PF | 0.75-0.85 |
| 4 | Company annual/CSR/sustainability report | Company-published report PDFs / ESG data tables | 0.55-0.70 |
| 5 | Official company website page | Foundation/community pages, ESG data centers, dated company pages | 0.45-0.60 |
| 6 | Third-party survey or press source | J.D. Power, press/news | 0.30-0.55 |
| 7 | AI candidate | Claude/Gemini second-chance result | capped at 0.85; marked AI Candidate |

AI never silently overwrites a structured-source value. If AI finds a value, the
Excel Evidence sheet marks it as an `AI Candidate` so an analyst can review it.
Official company website pages are separated into their own evidence tab/sheet
because they are useful for community-impact metrics but are company
self-reported rather than regulator verified. After compilation, the selected AI
provider(s) also review every value/gap for unit, scope, year, source-quality,
and peer-plausibility issues; their comments appear in `flag_reason` even when
the final flag remains green.

## Metrics currently supported

Operational and financial:

- `revenue`
- `transmission_line_miles`
- `rate_base`
- `operating_expenses_ferc`
- `saidi`
- `saifi`
- `caidi`
- `customers_served`
- `customer_satisfaction`
- `carbon_emissions`
- `renewable_pct`

Community/philanthropy:

- `foundation_grants_paid`
- `charitable_giving`
- `community_investment`
- `foundation_assets`
- `energy_assistance`
- `stem_education_giving`
- `num_grants`
- `volunteer_hours`
- `employee_match`

The orchestrator also fuzzy-matches common natural-language metric names to
these canonical metric keys, infers units for custom metrics when the user does
not specify one, infers ranking direction for custom metrics, then uses AI
fallback for truly custom metrics when an API key is configured.

## Ranking direction

Rank #1 is always the best performer, but "best" depends on the metric:

- **Lower is better** for outage frequency, outage duration, SAIFI, SAIDI,
  CAIDI, carbon/GHG emissions, complaints, disconnections, fines, violations,
  safety incidents, and cost/risk metrics.
- **Higher is better** for charitable giving, foundation grants, community
  investment, energy assistance, supplier-diversity spend, renewable energy
  share, customer satisfaction, volunteer hours, jobs/training, and other
  benefit/impact metrics.
- Custom metrics use keyword-based direction inference and document the assumed
  direction in the dashboard, Copilot prompt, Data Dictionary, Summary sheet,
  Per metric sheet, and Where Con Ed Stands sheet.

## Excel workbook output

The workbook is designed for an analyst handoff, not just a data dump.

- **Cover**: run summary, coverage, confidence mix, audit excerpt.
- **Summary**: brief executive summary with coverage, source mix, and Con Edison
  standing using metric-specific rank direction.
- **Where Con Ed Stands**: rank, peer median, leader/laggard, plain-English
  interpretation.
- **Benchmark**: wide company-by-metric table.
- **Per metric**: one block per metric with sources and confidence.
- **Evidence**: every value/null with source type, verification status, URL,
  page/table/snippet, extraction method, confidence, notes, error reason, and
  AI/deterministic flag reason.
- **Company Website Evidence**: official company website / ESG / CSR / community
  page evidence separated from regulated-source evidence.
- **Normalized metrics**: derived rows such as dollars per customer and percent
  of revenue when the inputs are available.
- **Data Dictionary**: definitions, units, plausible ranges, preferred source
  notes.
- **Benchmark Unit Glossary**: clean unit/direction reference for analysts.
- **Source Priority**: the source hierarchy used by the app.
- **Failures & gaps**: specific reasons for missing data.
- **AI Audit**: optional AI review and insights.
- **Attempts log**: hidden sheet with request attempts for debugging.

## Setup

```bash
git clone <your-repo-url>
cd <repo>
python -m venv .venv
source .venv/bin/activate       # Windows: .venv\Scripts\activate
pip install -r requirements.txt
playwright install chromium     # optional, for JS-heavy report pages
cp .env.example .env
```

Edit `.env` before running. At minimum, set a real SEC user agent with your name
or organization and contact email.

## Environment variables

| Variable | Purpose |
|---|---|
| `SEC_USER_AGENT` | Required for responsible SEC EDGAR access. Use a real contact email. |
| `ANTHROPIC_API_KEY` | Optional. Enables Claude fallback/review/insights. |
| `GOOGLE_API_KEY` | Optional. Enables Gemini fallback/review/insights. |
| `AI_ENABLED_PROVIDERS` | Optional CLI/env override. Comma-separated list such as `anthropic,gemini` or `gemini`. Leave blank to use all configured providers. Streamlit sidebar checkboxes override this interactively. |
| `ANTHROPIC_MODEL` | Optional audit/insight model override. Defaults to `claude-sonnet-4-6`. |
| `ANTHROPIC_FALLBACK_MODEL` | Optional fallback model override. Defaults to `claude-haiku-4-5-20251001`. |
| `GOOGLE_GEMINI_MODEL` | Optional Gemini model override. Defaults to `gemini-2.5-flash`. |
| `AUTO_DISCOVER_LATEST_DATA` | `1` by default. Discover latest official EIA/eGRID files from agency pages. Set `0` for pinned runs. |
| `EIA861_YEAR` | Optional EIA Form 861 annual year override. Leave blank/default for discovery. |
| `EIA861_URL` | Optional direct EIA ZIP override. |
| `EGRID_YEAR` | Optional eGRID year override. Leave blank/default for discovery. |
| `EGRID_URL` | Optional eGRID workbook override. |
| `AI_AUDIT_WEB_SEARCH` | `1` by default. Allow AI audit/quality scan/insights to use live web corroboration. |
| `GOOGLE_ENABLE_SEARCH_GROUNDING` | `1` by default. Allow Gemini fallback/review calls to use Google Search grounding when supported. |
| `CUSTOM_COMPANY_JSON` | Optional JSON mapping for custom company identifiers. |

Example `CUSTOM_COMPANY_JSON`:

```json
{
  "companies": [
    {
      "name": "Example Utility",
      "aliases": ["EXU"],
      "cik": "0000000000",
      "eia_op_ids": [12345],
      "eia_utility_names": ["Example Utility Company"],
      "ferc_respondent_ids": [999],
      "foundation_name": "Example Utility Foundation",
      "egrid_operator_names": ["Example Utility Company"],
      "state_puc_codes": ["NY-PSC"],
      "is_integrated_generator": false
    }
  ]
}
```

## Run locally

Streamlit:

```bash
streamlit run app.py
```

CLI:

```bash
python run.py \
  --companies "Con Edison" "Duke Energy" "Exelon" \
  --metrics revenue customers_served saidi saifi caidi community_investment carbon_emissions \
  --ai-provider gemini \
  --out results.xlsx

# Use both AI providers when both keys are configured:
python run.py \
  --companies "Con Edison" "National Grid USA" \
  --metrics carbon_emissions saifi community_investment \
  --ai-provider anthropic --ai-provider gemini \
  --out results.xlsx
```

## Deploy to Streamlit Cloud

1. Push the repo to GitHub.
2. Create a new Streamlit app pointing to `app.py` at the repo root.
3. Add secrets equivalent to `.env.example`, especially `SEC_USER_AGENT` and
   whichever AI key(s) you want to use.
4. Deploy. If Playwright report rendering is needed, keep `packages.txt` in the
   repo and run `playwright install chromium` locally for local testing.

## Important caveats

- A custom company name alone is not enough for regulated data. Add CIK, EIA ID,
  FERC respondent ID, eGRID operator names, and foundation details where possible.
- eGRID is a generation dataset. Pure transmission/distribution companies may
  legitimately have no plant-level Scope 1 generation emissions there; total
  Scope 1 for those companies usually has to come from CSR/sustainability
  reports because it is often fleet/fugitive gas rather than owned generation.
- Foundation giving from IRS/990 data is the foundation-paid slice only. It does
  not equal total corporate community investment.
- AI candidates are useful for discovery, but they should be reviewed before
  executive or regulatory use.

## Project layout

```text
app.py
run.py
requirements.txt
pipeline/
  models.py
  fetcher.py
  validate.py
  orchestrator.py
  ai_layer.py
  export.py
  normalize.py
  source_policy.py
extractors/
  company_registry.py
  company_resolver.py
  sec_edgar.py
  ferc_form1.py
  eia_reliability.py
  epa_egrid.py
  propublica_990.py
  jd_power.py
  csr_report.py
  ai_fallback.py
```

## License

MIT.
