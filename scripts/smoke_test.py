"""Offline smoke test for imports, flags, normalized metrics, and Excel export.

Run from the project root:
    python scripts/smoke_test.py
"""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pipeline.ai_layer import compute_standing, rule_based_flags, merged_flags, select_providers
import pipeline.ai_layer as ai_layer
from pipeline.company_website import collect_company_website_evidence
from pipeline.export import to_excel
from pipeline.models import DataPoint, ExtractionAttempt, make_failure
from pipeline.normalize import calculate_normalized_benchmarks


def main() -> None:
    attempt = ExtractionAttempt(
        source="Smoke Test Source",
        url="https://example.com",
        method="GET",
        status_code=200,
        content_type="application/json",
        response_bytes=2,
        response_preview="{}",
        selectors_matched=None,
        duration_ms=1,
        success=True,
    )
    dps = [
        DataPoint(
            company="Con Edison",
            metric="revenue",
            value=15.0,
            unit="$B",
            year="FY2024",
            source_url="https://example.com/sec",
            source_name="SEC EDGAR XBRL",
            confidence_score=0.95,
            attempts=[attempt],
            source_type="Government/regulatory structured source",
            extraction_method="smoke_test",
            verification_status="Verified",
        ),
        DataPoint(
            company="Con Edison",
            metric="customers_served",
            value=3_500_000,
            unit="customers",
            year="FY2024",
            source_url="https://example.com/eia",
            source_name="EIA Form 861",
            confidence_score=0.85,
            attempts=[attempt],
            source_type="Government/regulatory structured source",
            extraction_method="smoke_test",
            verification_status="Verified",
        ),
        DataPoint(
            company="Con Edison",
            metric="community_investment",
            value=20.0,
            unit="$M",
            year="FY2024",
            source_url="https://example.com/csr",
            source_name="CSR Report",
            confidence_score=0.60,
            attempts=[attempt],
            source_type="Company annual/CSR/sustainability report",
            extraction_method="smoke_test",
            verification_status="Review",
        ),
        make_failure(
            company="Con Edison",
            metric="carbon_emissions",
            reason="company is not an integrated generator; Scope 1 emissions from generation are not applicable",
            attempts=[],
        ),
    ]
    normalized = calculate_normalized_benchmarks(dps)
    assert normalized, "Expected at least one normalized metric"
    # Ranking direction smoke test: SAIFI ranks low-to-high; community investment ranks high-to-low.
    ranking_dps = [
        DataPoint("Con Edison", "saifi", 2.0, "interruptions/customer", "FY2024", "", "Smoke", 0.9),
        DataPoint("Peer A", "saifi", 1.0, "interruptions/customer", "FY2024", "", "Smoke", 0.9),
        DataPoint("Peer B", "saifi", 3.0, "interruptions/customer", "FY2024", "", "Smoke", 0.9),
        DataPoint("Con Edison", "community_investment", 5.0, "$M", "FY2024", "", "Smoke", 0.9),
        DataPoint("Peer A", "community_investment", 2.0, "$M", "FY2024", "", "Smoke", 0.9),
        DataPoint("Peer B", "community_investment", 8.0, "$M", "FY2024", "", "Smoke", 0.9),
    ]
    standings = compute_standing(ranking_dps, focus_company="Con Edison")
    assert standings["saifi"]["best"] == ("Peer A", 1.0), "SAIFI should rank lower values as best"
    assert standings["community_investment"]["best"] == ("Peer B", 8.0), "Community investment should rank higher values as best"

    # Hard-coded post-compile double-check: suspiciously tiny Scope 1 carbon
    # for a major T&D/gas utility should be flagged even if confidence is high.
    suspicious_carbon = [
        DataPoint(
            company="National Grid USA",
            metric="carbon_emissions",
            value=0.004,
            unit="M MT CO2e",
            year="FY2024",
            source_url="https://example.com/esg",
            source_name="CSR Report",
            confidence_score=0.90,
            attempts=[attempt],
            source_type="Company annual/CSR/sustainability report",
            extraction_method="smoke_test",
            verification_status="Verified",
        )
    ]
    carbon_flags = rule_based_flags(suspicious_carbon)
    assert carbon_flags[("National Grid USA", "carbon_emissions")]["flag"] == "🚩", "Tiny National Grid carbon value should be flagged"

    # Provider selection is explicit. In an offline/keyless environment these
    # should resolve to no configured providers rather than crashing.
    assert select_providers([]) == []
    assert isinstance(merged_flags(dps, providers=[]), dict)

    # AI feedback should be preserved in flag_reason even when AI agrees a
    # high-confidence row is OK.
    original_select = ai_layer.select_providers
    original_scan = ai_layer.ai_quality_scan
    try:
        ai_layer.select_providers = lambda providers=None: ["gemini"] if providers else []
        ai_layer.ai_quality_scan = lambda datapoints, provider=None: {
            ("Con Edison", "revenue"): {"flag": "✅", "reason": "Value is plausible for a large utility and source/unit look aligned."}
        }
        feedback_flags = ai_layer.merged_flags([dps[0]], providers=["gemini"])
        assert "AI[gemini]" in feedback_flags[("Con Edison", "revenue")]["reason"], "Expected AI OK feedback in flag reason"
    finally:
        ai_layer.select_providers = original_select
        ai_layer.ai_quality_scan = original_scan

    website_rows = collect_company_website_evidence(dps, flags=rule_based_flags(dps))
    assert any(r["company"] == "Con Edison" and r["metric"] == "community_investment" for r in website_rows), "Expected company website/CSR evidence row"

    flags = rule_based_flags(dps)
    out = Path(".cache/smoke_test.xlsx")
    out.parent.mkdir(exist_ok=True)
    to_excel(dps, out, audit_summary="Smoke audit", insights="- **Smoke:** OK", flags=flags)
    assert out.exists(), "Excel output was not created"
    from openpyxl import load_workbook
    wb = load_workbook(out, read_only=True)
    assert "Summary" in wb.sheetnames, "Expected Summary sheet in Excel export"
    assert "Where Con Ed Stands" in wb.sheetnames, "Expected standing sheet in Excel export"
    assert "Company Website Evidence" in wb.sheetnames, "Expected official company website evidence sheet"
    assert "Benchmark Unit Glossary" in wb.sheetnames, "Expected clean benchmark unit glossary sheet"
    print(f"Smoke test passed: {out}")


if __name__ == "__main__":
    main()
