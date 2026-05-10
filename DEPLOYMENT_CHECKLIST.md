# Deployment Checklist

Before sharing or deploying this tool:

1. Set `SEC_USER_AGENT` to a real contact string in Streamlit secrets.
2. Add `ANTHROPIC_API_KEY` and/or `GOOGLE_API_KEY` if you want AI fallback,
   AI quality review, AI web corroboration, and AI insights.
3. Leave latest-source discovery on unless you need a fully pinned historical run:
   - `AUTO_DISCOVER_LATEST_DATA=1`
   - EIA Form 861 annual reliability currently defaults/discovers the latest final annual release.
   - EPA eGRID discovers the latest official detailed workbook and falls back to eGRID2023 Rev. 2 when offline.
4. For custom companies, add identifiers through `CUSTOM_COMPANY_JSON`:
   - SEC CIK
   - EIA utility IDs and/or `eia_utility_names`
   - FERC respondent IDs
   - eGRID operator names if the company owns generation
   - Foundation EIN or foundation name
5. For custom metrics, include a unit in the name when possible, e.g. `supplier diversity spend ($M)`. If omitted, the tool now infers a likely unit and asks AI/source extraction to confirm it.
6. Run checks:

   ```bash
   python -m py_compile app.py run.py pipeline/*.py extractors/*.py
   python scripts/smoke_test.py
   streamlit run app.py
   ```

7. In the Excel workbook, review the Evidence and Failures & gaps sheets before
   using any AI Candidate values in a presentation. A green flag means the value
   is plausible/evidenced, not that an AI candidate has become a verified structured-source value.
