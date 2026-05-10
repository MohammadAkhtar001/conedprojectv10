"""Official company website evidence helpers.

This module does not replace the regulated-source pipeline.  It creates a
transparent ledger of values/pages that came from a company's own website,
CSR/ESG reports, sustainability data centers, or AI-discovered official pages.

The purpose is analyst trust: company self-reported evidence is useful for
community partnerships metrics, but it should be labeled separately from SEC,
EIA, EPA, FERC, IRS, and state PSC data.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Iterable, Optional
from urllib.parse import urlparse

from .models import DataPoint, METRICS


# Official domains used to classify URLs as company-owned.  This list is
# intentionally conservative.  Add domains as new registry companies are used.
OFFICIAL_DOMAINS: dict[str, tuple[str, ...]] = {
    "Con Edison": ("coned.com", "conedison.com", "oru.com"),
    "Duke Energy": ("duke-energy.com",),
    "National Grid USA": ("nationalgrid.com", "nationalgridus.com"),
    "Pacific Gas and Electric": ("pgecorp.com", "pge.com"),
    "Eversource Energy": ("eversource.com",),
    "Southern Company": ("southerncompany.com",),
    "PSEG Long Island": ("pseg.com", "psegliny.com"),
    "PSEG": ("pseg.com",),
    "Exelon": ("exeloncorp.com", "exelonutilities.com"),
    "FirstEnergy": ("firstenergycorp.com", "firstenergy.com"),
    "Central Hudson": ("cenhud.com",),
    "NYSEG": ("nyseg.com", "avangrid.com"),
    "Rochester Gas & Electric": ("rge.com", "avangrid.com"),
    "Orange & Rockland": ("oru.com", "coned.com"),
    "National Grid New England": ("nationalgrid.com", "nationalgridus.com"),
    "United Illuminating": ("uinet.com", "avangrid.com"),
    "Central Maine Power": ("cmpco.com", "avangrid.com"),
    "Unitil": ("unitil.com",),
    "Versant Power": ("versantpower.com",),
    "Long Island Power Authority": ("lipower.org",),
    "New York Power Authority": ("nypa.gov",),
    "PPL": ("pplweb.com", "pplelectric.com"),
    "Rhode Island Energy": ("rienergy.com",),
    "Dominion Energy": ("dominionenergy.com",),
    "American Electric Power": ("aep.com",),
    "Edison International": ("edison.com", "sce.com"),
    "Sempra": ("sempra.com", "sdge.com", "socalgas.com"),
    "Xcel Energy": ("xcelenergy.com",),
    "NextEra Energy": ("nexteraenergy.com", "fpl.com"),
    "Ameren": ("ameren.com",),
    "WEC Energy Group": ("wecenergygroup.com", "we-energies.com"),
    "DTE Energy": ("dteenergy.com",),
    "CMS Energy": ("cmsenergy.com", "consumersenergy.com"),
}


COMPANY_REPORT_SOURCE_TYPES = {
    "Company annual/CSR/sustainability report",
    "Official company website page",
}


@dataclass
class CompanyWebsiteEvidence:
    company: str
    metric: str
    metric_label: str
    value: Optional[float]
    unit: str
    year: Optional[str]
    page_or_report_type: str
    source_url: Optional[str]
    official_domain_match: str
    trust_label: str
    evidence_status: str
    snippet: Optional[str]
    notes: Optional[str]
    ai_feedback_in_flag: Optional[str]
    corroboration_role: str

    def to_dict(self) -> dict:
        return asdict(self)


def _host(url: Optional[str]) -> str:
    if not url:
        return ""
    try:
        parsed = urlparse(str(url).split("#", 1)[0])
        return (parsed.netloc or "").lower().removeprefix("www.")
    except Exception:
        return ""


def official_domain_for_company(company: str, url: Optional[str]) -> str:
    """Return the matching official domain, or empty string if not official."""
    host = _host(url)
    if not host:
        return ""
    for domain in OFFICIAL_DOMAINS.get(company, ()):  # exact registry company name
        domain_l = domain.lower().removeprefix("www.")
        if host == domain_l or host.endswith("." + domain_l):
            return domain
    return ""


def is_official_company_url(company: str, url: Optional[str]) -> bool:
    return bool(official_domain_for_company(company, url))


def page_type_for(dp: DataPoint) -> str:
    source_type = (dp.source_type or dp.inferred_source_type() or "").lower()
    source_name = (dp.source_name or "").lower()
    url = (dp.source_url or "").lower()
    if "sustainability" in source_type or "csr" in source_type or "esg" in source_type:
        return "Company ESG/CSR/sustainability report"
    if "annual report" in source_name or "annual-report" in url or "annual_report" in url:
        return "Company annual report / investor report"
    if any(x in url for x in ("sustainability", "esg", "responsibility", "corporate-responsibility")):
        return "Official sustainability / responsibility page"
    if "ai" in source_name or "gemini" in source_name or "claude" in source_name:
        return "AI-discovered official company page"
    return "Official company website page"


def trust_label_for(dp: DataPoint, official_domain: str) -> str:
    source_type = (dp.source_type or dp.inferred_source_type() or "").lower()
    source_name = (dp.source_name or "").lower()
    has_precise_evidence = bool(dp.snippet or dp.page or dp.table)
    if "ai" in source_name or "gemini" in source_name or "claude" in source_name:
        return "⚠️ AI-discovered company page"
    if "csr" in source_type or "sustainability" in source_type or "annual" in source_type:
        return "✅ Company report verified" if has_precise_evidence else "⚠️ Company report, limited snippet"
    if official_domain:
        return "⚠️ Official company website only"
    return "⚠️ Company self-reported source"


def _flag_feedback(flags: Optional[dict], company: str, metric: str) -> Optional[str]:
    if not flags:
        return None
    info = flags.get((company, metric)) or flags.get(f"{company}||{metric}")
    if not info:
        return None
    reason = str(info.get("reason", "")).strip()
    if not reason:
        return None
    return f"{info.get('flag', '').strip()} {reason}".strip()


def collect_company_website_evidence(
    datapoints: Iterable[DataPoint],
    *,
    flags: Optional[dict] = None,
    include_attempted: bool = True,
) -> list[dict]:
    """Build rows for the Official Company Website Data tab/sheet.

    Includes successful values from company reports/official domains and, when
    useful, failed CSR/company-page attempts so analysts can see where a company
    page was tried but did not yield a benchmark value.
    """
    rows: list[CompanyWebsiteEvidence] = []
    seen: set[tuple[str, str, Optional[str], Optional[float]]] = set()

    for dp in datapoints:
        source_type = dp.source_type or dp.inferred_source_type()
        official_domain = official_domain_for_company(dp.company, dp.source_url)
        is_company_report = source_type in COMPANY_REPORT_SOURCE_TYPES or "CSR" in (dp.source_name or "") or "Sustainability" in (dp.source_name or "")
        is_official = bool(official_domain)

        if dp.ok and (is_company_report or is_official):
            key = (dp.company, dp.metric, dp.source_url, dp.value)
            if key in seen:
                continue
            seen.add(key)
            rows.append(CompanyWebsiteEvidence(
                company=dp.company,
                metric=dp.metric,
                metric_label=METRICS.get(dp.metric, {}).get("label", dp.metric),
                value=dp.value,
                unit=dp.unit,
                year=dp.year,
                page_or_report_type=page_type_for(dp),
                source_url=dp.source_url,
                official_domain_match=official_domain,
                trust_label=trust_label_for(dp, official_domain),
                evidence_status=dp.evidence_status(),
                snippet=dp.snippet,
                notes=dp.notes,
                ai_feedback_in_flag=_flag_feedback(flags, dp.company, dp.metric),
                corroboration_role=(
                    "Primary source for this metric" if is_company_report
                    else "Official company corroboration / supporting page"
                ),
            ))
            continue

        if include_attempted and not dp.ok:
            attempted_urls: list[str] = []
            for a in dp.attempts or []:
                if a.url and official_domain_for_company(dp.company, a.url):
                    attempted_urls.append(a.url)
            # CSR failures often put the URL in notes instead of attempts.
            notes = dp.notes or ""
            if "CSR URL:" in notes:
                candidate = notes.split("CSR URL:", 1)[1].split("|", 1)[0].strip()
                if candidate.startswith("http") and official_domain_for_company(dp.company, candidate):
                    attempted_urls.append(candidate)
            for url in dict.fromkeys(attempted_urls):
                key = (dp.company, dp.metric, url, None)
                if key in seen:
                    continue
                seen.add(key)
                rows.append(CompanyWebsiteEvidence(
                    company=dp.company,
                    metric=dp.metric,
                    metric_label=METRICS.get(dp.metric, {}).get("label", dp.metric),
                    value=None,
                    unit=dp.unit,
                    year=dp.year,
                    page_or_report_type="Official company page attempted",
                    source_url=url,
                    official_domain_match=official_domain_for_company(dp.company, url),
                    trust_label="🚩 Official page tried; value not extracted",
                    evidence_status="Missing",
                    snippet=None,
                    notes=(dp.error or {}).get("reason") if dp.error else dp.notes,
                    ai_feedback_in_flag=_flag_feedback(flags, dp.company, dp.metric),
                    corroboration_role="Attempted source / gap-closing lead",
                ))

    # Stable ordering: company, report-derived first, then metric name.
    def _sort_key(row: CompanyWebsiteEvidence):
        trust_rank = 0 if row.trust_label.startswith("✅") else 1 if row.value is not None else 2
        return (row.company, trust_rank, row.metric_label, row.source_url or "")

    return [r.to_dict() for r in sorted(rows, key=_sort_key)]
