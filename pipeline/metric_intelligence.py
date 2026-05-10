"""
Metric routing and unit inference helpers.

This module centralizes the logic for user-entered metrics so the UI,
orchestrator, Excel export, and AI fallback all interpret custom metrics the
same way.
"""

from __future__ import annotations

import re
from typing import Optional

from .models import METRICS


# Maps free-text metric names typed by users to standard METRICS keys.
# Each tuple: (keywords-that-must-all-be-present, target_metric_key).
# Checked in order -- first match wins, so list more specific groups first.
METRIC_ALIASES: list[tuple[tuple[str, ...], str]] = [
    # Foundation-specific
    (("foundation", "asset"),       "foundation_assets"),
    (("foundation", "grant"),       "foundation_grants_paid"),
    (("foundation", "giving"),      "foundation_grants_paid"),
    # STEM / education
    (("stem",),                     "stem_education_giving"),
    (("education", "giving"),       "stem_education_giving"),
    (("education", "grant"),        "stem_education_giving"),
    (("education", "program"),      "stem_education_giving"),
    (("program", "education"),      "stem_education_giving"),
    (("scholarship",),              "stem_education_giving"),
    (("workforce", "develop"),      "stem_education_giving"),
    # Energy assistance
    (("energy", "assistance"),      "energy_assistance"),
    (("liheap",),                   "energy_assistance"),
    (("hardship",),                 "energy_assistance"),
    (("bill", "assistance"),        "energy_assistance"),
    (("low", "income"),             "energy_assistance"),
    # Community investment
    (("community", "invest"),       "community_investment"),
    (("community", "giving"),       "community_investment"),
    (("community", "develop"),      "community_investment"),
    (("economic", "develop"),       "community_investment"),
    (("infrastructure", "invest"),  "community_investment"),
    # Volunteering / matching
    (("volunteer",),                "volunteer_hours"),
    (("employee", "match"),         "employee_match"),
    (("matching", "gift"),          "employee_match"),
    # Grant counts
    (("number", "grant"),           "num_grants"),
    (("count", "grant"),            "num_grants"),
    # Charitable giving generic
    (("total", "giving"),           "charitable_giving"),
    (("charitable",),               "charitable_giving"),
    (("philanthrop",),              "charitable_giving"),
    # Renewable / clean energy
    (("renewable",),                "renewable_pct"),
    (("clean", "energy"),           "renewable_pct"),
    (("solar",),                    "renewable_pct"),
    (("wind",),                     "renewable_pct"),
    # Carbon / emissions
    (("scope", "1"),                "carbon_emissions"),
    (("co2",),                      "carbon_emissions"),
    (("co₂",),                      "carbon_emissions"),
    (("carbon", "emission"),        "carbon_emissions"),
    (("greenhouse",),               "carbon_emissions"),
    (("ghg",),                      "carbon_emissions"),
    # Reliability
    (("saifi",),                    "saifi"),
    (("frequency", "interrupt"),    "saifi"),
    (("outage", "frequency"),       "saifi"),
    (("caidi",),                    "caidi"),
    (("restoration",),              "caidi"),
    (("saidi",),                    "saidi"),
    (("outage", "duration"),        "saidi"),
    (("outage",),                   "saidi"),
    (("reliability",),              "saidi"),
    (("customer", "served"),        "customers_served"),
    (("customer", "count"),         "customers_served"),
    (("electric", "customer"),      "customers_served"),
    # Customer satisfaction
    (("customer", "satisf"),        "customer_satisfaction"),
    (("jdpower",),                  "customer_satisfaction"),
    (("j.d. power",),               "customer_satisfaction"),
    (("nps",),                      "customer_satisfaction"),
    # FERC / utility asset and cost metrics
    (("operating", "expense"),     "operating_expenses_ferc"),
    (("operation", "maintenance"), "operating_expenses_ferc"),
    (("opex",),                    "operating_expenses_ferc"),
    (("rate", "base"),            "rate_base"),
    (("net", "plant"),            "rate_base"),
    (("transmission", "mile"),    "transmission_line_miles"),
    (("line", "mile"),            "transmission_line_miles"),
    # Revenue
    (("revenue",),                  "revenue"),
    (("sales",),                    "revenue"),
]


def normalize_metric_name(text: str) -> str:
    n = str(text or "").lower().replace("co₂", "co2")
    n = re.sub(r"[_\-/.,]", " ", n)
    n = re.sub(r"\s+", " ", n).strip()
    return n


def fuzzy_match_metric(user_metric: str) -> Optional[str]:
    """Return the closest known METRICS key for a free-text metric name,
    or None if nothing reasonable matches."""
    if user_metric in METRICS:
        return user_metric
    n = normalize_metric_name(user_metric)
    if not n:
        return None
    for keywords, target in METRIC_ALIASES:
        if all(kw in n for kw in keywords):
            return target
    return None


def _explicit_unit_from_text(text: str) -> Optional[str]:
    """Extract units the user wrote directly in the custom metric name."""
    raw = str(text or "")
    low = raw.lower()

    # Parenthetical units are common: "local spend ($M)", "SAIFI (events/customer)".
    paren_units = re.findall(r"\(([^()]*(?:\$|%|mwh|kwh|co2|co₂|customer|hour|hr|mile|score|index)[^()]*)\)", raw, flags=re.I)
    if paren_units:
        candidate = paren_units[-1].strip()
        return _canonical_unit(candidate)

    # Direct tokens in the text.
    for token in ("$b", "usd billions", "billion dollars", "$m", "usd millions", "million dollars",
                  "%", "percent", "percentage", "mmtco2e", "m mt co2", "mt co2e",
                  "metric tons co2e", "metric tons", "tco2e", "mwh", "gwh", "kwh",
                  "hours", "hrs", "customers", "miles"):
        if token in low:
            return _canonical_unit(token)
    return None


def _canonical_unit(unit_text: str) -> str:
    u = str(unit_text or "").strip().lower().replace("co₂", "co2")
    u = re.sub(r"\s+", " ", u)
    if u in {"$b", "usd billions", "billion dollars", "billions", "billion"}:
        return "$B"
    if u in {"$m", "usd millions", "million dollars", "millions", "million"}:
        return "$M"
    if "%" in u or "percent" in u or "percentage" in u:
        return "%"
    if "mmt" in u or "m mt" in u or "million metric" in u:
        return "M MT CO2e"
    if "co2" in u or "metric tons" in u or "tco2" in u:
        return "M MT CO2e"
    if "gwh" in u:
        return "GWh"
    if "mwh" in u:
        return "MWh"
    if "kwh" in u:
        return "kWh"
    if "hour" in u or "hr" in u:
        return "hrs/yr"
    if "customer" in u:
        return "customers"
    if "mile" in u:
        return "miles"
    if "score" in u or "index" in u:
        return "/100"
    return unit_text.strip()


def infer_metric_unit(user_metric: str) -> tuple[str, str]:
    """Best-effort guess at unit + description for an unknown metric name.

    Returns (unit, short_description). If the metric fuzzy-matches a standard
    metric, the standard metric's unit and definition are returned. If the user
    wrote an explicit unit in the name, that unit wins. Otherwise, keyword rules
    infer common utility/philanthropy units.
    """
    explicit = _explicit_unit_from_text(user_metric)
    if explicit:
        return explicit, f"Inferred explicit unit from the metric name: {explicit}"

    matched = fuzzy_match_metric(user_metric)
    if matched:
        meta = METRICS[matched]
        return meta["unit"], (
            f"Routed to standard metric '{meta['label']}' -- "
            f"{meta['description']}"
        )

    n = normalize_metric_name(user_metric)

    # Money-like terms
    if any(kw in n for kw in ("revenue", "sales", "income", "profit", "earnings", "ebitda")):
        return "$B", "Inferred unit -- financial figure, likely billions of dollars"
    if any(kw in n for kw in ("giving", "donat", "grant", "funding", "investment", "philanthrop",
                              "match", "assistance", "scholarship", "spending", "expenditure",
                              "expense", "expenses", "cost", "opex",
                              "supplier diversity spend", "community benefit")):
        return "$M", "Inferred unit -- spending / investment figure, likely millions of dollars"

    # Percentages / rates
    if any(kw in n for kw in ("%", " pct", "percent", "percentage", "share", "ratio", " rate", "proportion")):
        return "%", "Inferred unit -- percentage"

    # Time / hours
    if "hours" in n or "hrs" in n:
        return "hrs/yr", "Inferred unit -- hours per year"
    if any(kw in n for kw in ("minutes", "saidi", "caidi", "outage duration")):
        return "min/yr", "Inferred unit -- minutes per year (reliability metric)"
    if any(kw in n for kw in ("saifi", "outage frequency", "interruptions")):
        return "interruptions/customer", "Inferred unit -- interruptions per customer per year"

    # Counts
    if any(kw in n for kw in ("number of", "num of", "count of", "count", "total grants", "grants paid")):
        return "count", "Inferred unit -- count of items"

    # Emissions
    if any(kw in n for kw in ("emission", "co2", "carbon", "ghg", "greenhouse", "scope 1", "scope 2", "scope 3")):
        return "M MT CO2e", "Inferred unit -- million metric tons CO2 equivalent"

    # Energy
    if "gwh" in n or "gigawatt hour" in n:
        return "GWh", "Inferred unit -- gigawatt-hours"
    if any(kw in n for kw in ("mwh", "megawatt", "kwh", "kilowatt")):
        return "MWh", "Inferred unit -- megawatt-hours"

    # Physical network
    if any(kw in n for kw in ("mile", "circuit", "line length")):
        return "miles", "Inferred unit -- miles"

    # Score / index. Use word-boundary matching so "operating" does not
    # accidentally trigger "rating".
    if any(re.search(r"(?<![a-z0-9])" + re.escape(kw) + r"(?![a-z0-9])", n)
           for kw in ("score", "index", "rating", "nps")):
        return "/100", "Inferred unit -- score/index (normalized to 100 if possible)"

    return "", "Custom metric -- unit could not be inferred from the name; AI will infer it from the source if enabled"



# ── Ranking direction inference ─────────────────────────────────────────────
# A benchmark rank is only meaningful when the tool knows whether a high value
# is good, bad, or simply a scale indicator.  Standard metrics use METRICS.
# Custom metrics are inferred with conservative keyword rules so "outage
# frequency" and "carbon emissions" rank low→high, while "foundation giving"
# and "volunteer hours" rank high→low.
LOWER_IS_BETTER_KEYWORDS = (
    "emission", "carbon", "co2", "co₂", "ghg", "greenhouse", "methane",
    "fugitive", "leak", "leaks", "saidi", "saifi", "caidi", "outage",
    "interruption", "interruptions", "duration", "restoration", "complaint",
    "complaints", "disconnection", "disconnect", "shutoff", "arrearage",
    "arrears", "late payment", "bad debt", "write off", "writeoff", "cost",
    "expense", "expenses", "opex", "ratepayer cost", "customer bill", "bill impact",
    "fine", "penalty", "violation", "incident", "injury", "osha", "lost time",
    "fatality", "waste", "water use", "water usage", "energy intensity",
    "emissions intensity", "forced outage", "unplanned outage", "downtime",
)

HIGHER_IS_BETTER_KEYWORDS = (
    "giving", "donation", "donations", "grant", "grants", "philanthropy",
    "community investment", "investment", "assistance", "funding", "scholarship",
    "volunteer", "match", "matching", "supplier diversity", "diversity spend",
    "local spend", "mwbe", "jobs", "workforce", "training", "renewable",
    "clean energy", "zero carbon", "satisfaction", "nps", "score", "rating",
    "revenue", "income", "profit", "earnings", "assets", "customers served",
    "customer count", "line miles", "miles", "rate base", "capex", "capital investment",
    "economic development", "tree planting", "trees", "hours",
)

# When both sets match, these more-specific phrases decide the direction first.
DIRECTION_OVERRIDES: list[tuple[str, bool, str]] = [
    ("outage frequency", True, "Reliability frequency metric: fewer interruptions is better."),
    ("outage duration", True, "Reliability duration metric: fewer outage minutes is better."),
    ("carbon emission", True, "Emissions metric: lower greenhouse-gas emissions is better."),
    ("scope 1", True, "Scope 1 emissions metric: lower emissions is better."),
    ("scope 2", True, "Scope 2 emissions metric: lower emissions is better."),
    ("scope 3", True, "Scope 3 emissions metric: lower emissions is better."),
    ("customer complaint", True, "Customer complaint metric: fewer complaints is better."),
    ("safety incident", True, "Safety incident metric: fewer incidents is better."),
    ("foundation giving", False, "Giving metric: higher giving is better for community-impact benchmarking."),
    ("foundation grant", False, "Grant metric: higher grantmaking is better for community-impact benchmarking."),
    ("charitable giving", False, "Giving metric: higher giving is better for community-impact benchmarking."),
    ("community investment", False, "Community-investment metric: higher investment is better."),
    ("volunteer hour", False, "Volunteer engagement metric: higher hours are better."),
    ("supplier diversity", False, "Supplier-diversity spend/share: higher is better."),
    ("renewable", False, "Renewable/clean-energy share: higher is better."),
    ("customer satisfaction", False, "Satisfaction score: higher score is better."),
]


def infer_metric_direction(user_metric: str) -> tuple[bool, str]:
    """Return (lower_is_better, explanation) for standard or custom metrics.

    The boolean is intentionally simple because charts/ranks need a binary sort
    order.  The explanation is shown in prompts/Excel so an analyst knows why a
    custom metric was ranked low→high or high→low.
    """
    matched = fuzzy_match_metric(user_metric)
    if matched:
        meta = METRICS[matched]
        if bool(meta.get("lower_is_better", False)):
            return True, f"Standard metric '{meta.get('label', matched)}': lower values rank better."
        return False, f"Standard metric '{meta.get('label', matched)}': higher values rank better."

    n = normalize_metric_name(user_metric)
    if not n:
        return False, "Unknown metric direction; defaulting to higher-is-better."

    for phrase, lower, reason in DIRECTION_OVERRIDES:
        if phrase in n:
            return lower, reason

    lower_hits = [kw for kw in LOWER_IS_BETTER_KEYWORDS if kw in n]
    higher_hits = [kw for kw in HIGHER_IS_BETTER_KEYWORDS if kw in n]

    if lower_hits and not higher_hits:
        return True, f"Inferred lower-is-better from keyword(s): {', '.join(lower_hits[:3])}."
    if higher_hits and not lower_hits:
        return False, f"Inferred higher-is-better from keyword(s): {', '.join(higher_hits[:3])}."
    if lower_hits and higher_hits:
        # Prefer lower-is-better for risk/cost/reliability/environment words.
        risk_words = {"emission", "carbon", "co2", "ghg", "outage", "complaint", "cost", "expense", "incident", "violation"}
        if any(any(rw in hit for rw in risk_words) for hit in lower_hits):
            return True, (
                "Inferred lower-is-better because risk/cost/environment keywords "
                f"were present ({', '.join(lower_hits[:3])})."
            )
        return False, (
            "Inferred higher-is-better because community/benefit keywords "
            f"were present ({', '.join(higher_hits[:3])})."
        )

    return False, "No direction-specific keywords found; defaulting to higher-is-better."


def is_lower_better(user_metric: str) -> bool:
    return infer_metric_direction(user_metric)[0]


def metric_direction_text(user_metric: str) -> str:
    lower, _ = infer_metric_direction(user_metric)
    return "lower is better" if lower else "higher is better"

def metric_context(user_metric: str) -> dict[str, str | bool | None]:
    """Return a consistent context block for UI, AI prompts, and exports."""
    lower_better, direction_reason = infer_metric_direction(user_metric)
    matched = fuzzy_match_metric(user_metric)
    if matched:
        meta = METRICS[matched]
        return {
            "input_metric": user_metric,
            "matched_metric": matched,
            "label": meta.get("label", matched),
            "unit": meta.get("unit", ""),
            "description": meta.get("description", ""),
            "expected_range": meta.get("expected_range", ""),
            "lower_is_better": bool(lower_better),
            "direction": "lower is better" if lower_better else "higher is better",
            "direction_reason": direction_reason,
            "is_standard_or_routed": True,
        }
    unit, desc = infer_metric_unit(user_metric)
    return {
        "input_metric": user_metric,
        "matched_metric": None,
        "label": user_metric,
        "unit": unit,
        "description": desc,
        "expected_range": "n/a (custom metric -- AI/source-specific plausibility check)",
        "lower_is_better": bool(lower_better),
        "direction": "lower is better" if lower_better else "higher is better",
        "direction_reason": direction_reason,
        "is_standard_or_routed": False,
    }
