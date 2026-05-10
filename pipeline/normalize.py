"""Normalized benchmark calculations.

Raw utility metrics are often size-driven. This module creates secondary
benchmarks such as dollars per customer and philanthropy as a percentage of
revenue when the required numerator/denominator datapoints are available.
"""

from __future__ import annotations

from statistics import mean, median
from typing import Iterable

from .models import DataPoint, METRICS


NORMALIZED_METRICS = [
    {
        "metric": "foundation_grants_paid_per_customer",
        "label": "Foundation grants paid per customer",
        "numerator": "foundation_grants_paid",
        "denominator": "customers_served",
        "unit": "$/customer",
        "numerator_multiplier": 1_000_000.0,
        "denominator_multiplier": 1.0,
        "formula": "foundation_grants_paid ($M) * 1,000,000 / customers_served",
    },
    {
        "metric": "charitable_giving_per_customer",
        "label": "Charitable giving per customer",
        "numerator": "charitable_giving",
        "denominator": "customers_served",
        "unit": "$/customer",
        "numerator_multiplier": 1_000_000.0,
        "denominator_multiplier": 1.0,
        "formula": "charitable_giving ($M) * 1,000,000 / customers_served",
    },
    {
        "metric": "community_investment_per_customer",
        "label": "Community investment per customer",
        "numerator": "community_investment",
        "denominator": "customers_served",
        "unit": "$/customer",
        "numerator_multiplier": 1_000_000.0,
        "denominator_multiplier": 1.0,
        "formula": "community_investment ($M) * 1,000,000 / customers_served",
    },
    {
        "metric": "energy_assistance_per_customer",
        "label": "Energy assistance per customer",
        "numerator": "energy_assistance",
        "denominator": "customers_served",
        "unit": "$/customer",
        "numerator_multiplier": 1_000_000.0,
        "denominator_multiplier": 1.0,
        "formula": "energy_assistance ($M) * 1,000,000 / customers_served",
    },
    {
        "metric": "stem_education_giving_per_customer",
        "label": "STEM / education giving per customer",
        "numerator": "stem_education_giving",
        "denominator": "customers_served",
        "unit": "$/customer",
        "numerator_multiplier": 1_000_000.0,
        "denominator_multiplier": 1.0,
        "formula": "stem_education_giving ($M) * 1,000,000 / customers_served",
    },
    {
        "metric": "revenue_per_customer",
        "label": "Revenue per customer",
        "numerator": "revenue",
        "denominator": "customers_served",
        "unit": "$/customer",
        "numerator_multiplier": 1_000_000_000.0,
        "denominator_multiplier": 1.0,
        "formula": "revenue ($B) * 1,000,000,000 / customers_served",
    },
    {
        "metric": "charitable_giving_pct_revenue",
        "label": "Charitable giving as % of revenue",
        "numerator": "charitable_giving",
        "denominator": "revenue",
        "unit": "% of revenue",
        "numerator_multiplier": 1_000_000.0,
        "denominator_multiplier": 1_000_000_000.0,
        "post_multiplier": 100.0,
        "formula": "charitable_giving ($M) / revenue ($B) * 100",
    },
    {
        "metric": "community_investment_pct_revenue",
        "label": "Community investment as % of revenue",
        "numerator": "community_investment",
        "denominator": "revenue",
        "unit": "% of revenue",
        "numerator_multiplier": 1_000_000.0,
        "denominator_multiplier": 1_000_000_000.0,
        "post_multiplier": 100.0,
        "formula": "community_investment ($M) / revenue ($B) * 100",
    },
]


def calculate_normalized_benchmarks(datapoints: Iterable[DataPoint]) -> list[dict]:
    """Return row dictionaries for normalized metrics that can be computed."""
    lookup: dict[tuple[str, str], DataPoint] = {}
    for dp in datapoints:
        if dp.ok and dp.value is not None:
            lookup[(dp.company, dp.metric)] = dp

    rows: list[dict] = []
    companies = sorted({dp.company for dp in datapoints})
    for spec in NORMALIZED_METRICS:
        metric_rows = []
        for company in companies:
            num = lookup.get((company, spec["numerator"]))
            den = lookup.get((company, spec["denominator"]))
            if not num or not den or den.value in (None, 0):
                continue
            numerator_value = float(num.value) * float(spec.get("numerator_multiplier", 1.0))
            denominator_value = float(den.value) * float(spec.get("denominator_multiplier", 1.0))
            if denominator_value == 0:
                continue
            value = numerator_value / denominator_value
            value *= float(spec.get("post_multiplier", 1.0))
            metric_rows.append({
                "company": company,
                "metric": spec["metric"],
                "label": spec["label"],
                "value": value,
                "unit": spec["unit"],
                "numerator_metric": spec["numerator"],
                "numerator_label": METRICS.get(spec["numerator"], {}).get("label", spec["numerator"]),
                "numerator_value": num.value,
                "numerator_unit": num.unit,
                "denominator_metric": spec["denominator"],
                "denominator_label": METRICS.get(spec["denominator"], {}).get("label", spec["denominator"]),
                "denominator_value": den.value,
                "denominator_unit": den.unit,
                "formula": spec["formula"],
                "confidence_min": min(float(num.confidence_score or 0.0), float(den.confidence_score or 0.0)),
                "status": "Derived",
                "notes": "Derived from verified/candidate source datapoints; inspect Evidence sheet for underlying sources.",
            })
        if not metric_rows:
            continue
        values = [r["value"] for r in metric_rows]
        avg = mean(values)
        med = median(values)
        for r in metric_rows:
            r["peer_average"] = avg
            r["peer_median"] = med
            r["vs_peer_median_pct"] = ((r["value"] - med) / med * 100.0) if med else None
            rows.append(r)
    return rows
