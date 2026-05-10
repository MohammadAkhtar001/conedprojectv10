#!/usr/bin/env python3
"""
CLI entry point.

Usage:
    python run.py --companies "Con Edison" "Duke Energy" \\
                  --metrics revenue charitable_giving carbon_emissions \\
                  --out results.xlsx [--csv results.csv] [--json results.json]
"""

from __future__ import annotations
import argparse
import json
import logging
import sys
from pathlib import Path

# Path bootstrap so this script works from any CWD
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

# Load .env if present
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from pipeline.orchestrator import run_pipeline
from pipeline.metric_intelligence import fuzzy_match_metric, infer_metric_unit
from pipeline.export import to_csv, to_excel
from pipeline.ai_layer import verify, generate_insights, select_providers, merged_flags, rule_based_flags
from pipeline.models import METRICS


def main():
    p = argparse.ArgumentParser(description="Utility Benchmark Pipeline")
    p.add_argument("--companies", nargs="+", required=True,
                   help="Company names (must match registry; see extractors/company_registry.py)")
    p.add_argument("--metrics", nargs="+", required=True,
                   help=f"Metric keys: {', '.join(METRICS.keys())}")
    p.add_argument("--out", default="results.xlsx",
                   help="Path to Excel output (default: results.xlsx)")
    p.add_argument("--csv", default=None, help="Optional CSV output path")
    p.add_argument("--json", default=None, help="Optional JSON output path")
    p.add_argument("--no-ai", action="store_true",
                   help="Skip AI fallback, verification, quality scan, and insights even if API keys are set")
    p.add_argument("--ai-provider", action="append", choices=["anthropic", "gemini"],
                   help=("AI provider to use. Repeat to use both. Default: all configured. "
                         "Examples: --ai-provider gemini, or --ai-provider anthropic --ai-provider gemini"))
    p.add_argument("--verbose", "-v", action="store_true")
    args = p.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(name)-22s %(levelname)-7s %(message)s",
    )

    for m in args.metrics:
        if m not in METRICS:
            matched = fuzzy_match_metric(m)
            unit, desc = infer_metric_unit(m)
            if matched:
                print(f"Custom metric '{m}' will route to '{matched}' ({METRICS[matched]['label']}).")
            else:
                print(f"Custom metric '{m}' accepted; inferred unit: {unit or 'AI/source-inferred'} ({desc}).")

    providers = [] if args.no_ai else select_providers(args.ai_provider)
    if args.no_ai:
        print("AI disabled (--no-ai).")
    elif providers:
        print("AI providers enabled: " + ", ".join(providers))
    else:
        print("No configured/selected AI providers. Structured extractors only.")

    print(f"Running pipeline for {len(args.companies)} companies x {len(args.metrics)} metrics...")
    datapoints = run_pipeline(
        args.companies,
        args.metrics,
        use_ai_fallback=bool(providers),
        ai_providers=providers,
    )

    n_ok = sum(1 for dp in datapoints if dp.ok)
    n_fail = len(datapoints) - n_ok
    print(f"Done. {n_ok} succeeded, {n_fail} returned null (with reason).")

    audit = None
    insights = None
    if providers:
        audits = []
        insight_blocks = []
        for provider in providers:
            print(f"Running AI verification with {provider}...")
            provider_audit = verify(datapoints, provider=provider)
            if provider_audit:
                audits.append(f"[{provider}]\n{provider_audit}")
                print("\n-- AI Audit --\n" + provider_audit + "\n")
            print(f"Generating insights with {provider}...")
            provider_insights = generate_insights(datapoints, provider_audit, provider=provider)
            if provider_insights:
                insight_blocks.append(f"[{provider}]\n{provider_insights}")
                print("\n-- AI Insights --\n" + provider_insights + "\n")
        audit = "\n\n".join(audits) if audits else None
        insights = "\n\n".join(insight_blocks) if insight_blocks else None

    flags = rule_based_flags(datapoints) if not providers else merged_flags(datapoints, providers=providers)
    out_path = Path(args.out)
    to_excel(datapoints, out_path, audit_summary=audit, insights=insights, flags=flags)
    print(f"Excel  -> {out_path}")

    if args.csv:
        to_csv(datapoints, args.csv)
        print(f"CSV    -> {args.csv}")

    if args.json:
        with open(args.json, "w") as f:
            json.dump([dp.to_dict() for dp in datapoints], f, indent=2, default=str)
        print(f"JSON   -> {args.json}")


if __name__ == "__main__":
    main()
