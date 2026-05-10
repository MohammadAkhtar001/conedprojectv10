"""
Source hierarchy and evidence-status helpers.

This module encodes the product rule for the benchmarking tool: government
and regulator-of-record sources are preferred, company reports are acceptable
with caveats, and AI-derived values are candidates unless they include precise
source evidence.  The helpers are intentionally deterministic so the UI and
Excel export can explain data quality without needing an AI key.
"""

from __future__ import annotations
from typing import Any


SOURCE_PRIORITY: list[dict[str, Any]] = [
    {
        "rank": 1,
        "source_type": "Government/regulatory structured source",
        "examples": "SEC EDGAR XBRL, EIA Form 861, EPA eGRID, FERC eForms/XBRL",
        "confidence_band": "0.90-0.95",
        "use_when": "A regulator publishes structured machine-readable data for the metric.",
    },
    {
        "rank": 2,
        "source_type": "Government/regulatory filing or PDF",
        "examples": "State PSC/DPS orders, rate-case filings, annual reliability filings",
        "confidence_band": "0.80-0.90",
        "use_when": "The source is official but requires document extraction or table parsing.",
    },
    {
        "rank": 3,
        "source_type": "IRS/nonprofit return API",
        "examples": "ProPublica Nonprofit Explorer backed by IRS Form 990/990-PF",
        "confidence_band": "0.75-0.85",
        "use_when": "The metric is foundation giving, grants paid, assets, or grant count.",
    },
    {
        "rank": 4,
        "source_type": "Company annual/CSR/sustainability report",
        "examples": "Annual report PDF, sustainability report PDF, corporate responsibility report",
        "confidence_band": "0.55-0.70",
        "use_when": "The company self-discloses the metric and no regulator source exists.",
    },
    {
        "rank": 5,
        "source_type": "Official company website page",
        "examples": "Official community pages, ESG data centers, foundation pages, company-hosted press releases",
        "confidence_band": "0.45-0.60",
        "use_when": "A company self-reports the information on its own website, but no dated filing/report table is available.",
    },
    {
        "rank": 6,
        "source_type": "Third-party survey or press source",
        "examples": "J.D. Power public release, press release, news article",
        "confidence_band": "0.30-0.55",
        "use_when": "No official source exists or the metric is a published survey score.",
    },
    {
        "rank": 7,
        "source_type": "AI candidate",
        "examples": "Claude/Gemini web-search fallback value",
        "confidence_band": "0.20-0.85 cap",
        "use_when": "Structured extractors failed; value must be reviewed before executive use.",
    },
]


def infer_source_type(source_name: str | None) -> str:
    """Infer a human-readable source category from a DataPoint.source_name."""
    s = (source_name or "").lower()
    if not s:
        return "Missing"
    if "ai" in s or "claude" in s or "gemini" in s:
        return "AI candidate"
    if "sec" in s or "edgar" in s or "ferc" in s or "eia" in s or "epa" in s or "egrid" in s:
        return "Government/regulatory structured source"
    if "psc" in s or "dps" in s or "public service commission" in s:
        return "Government/regulatory filing or PDF"
    if "propublica" in s or "irs" in s or "990" in s:
        return "IRS/nonprofit return API"
    if "csr" in s or "sustainability" in s or "annual report" in s:
        return "Company annual/CSR/sustainability report"
    if "official company" in s or "company website" in s or "foundation page" in s:
        return "Official company website page"
    if "j.d. power" in s or "jd power" in s or "press" in s or "news" in s:
        return "Third-party survey or press source"
    return "Other public source"


def verification_status(*, ok: bool, source_name: str | None, confidence: float | None) -> str:
    """Return Verified, Candidate, Missing, or Review."""
    if not ok:
        return "Missing"
    c = confidence or 0.0
    source_type = infer_source_type(source_name)
    if source_type == "AI candidate":
        return "AI Candidate"
    if source_type.startswith("Government") and c >= 0.80:
        return "Verified"
    if source_type == "IRS/nonprofit return API" and c >= 0.75:
        return "Verified"
    if source_type == "Official company website page" and c >= 0.45:
        return "Review"
    if c >= 0.60:
        return "Review"
    return "Candidate"
