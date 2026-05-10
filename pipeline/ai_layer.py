"""
Optional AI-driven verification + insights layer.

Supports two providers:
  - Anthropic Claude (paid, with web_search support for AI fallback)
  - Google Gemini (with optional Google Search grounding)

When BOTH keys are set, verify/insights/quality_scan can run twice — once
per provider — so the user gets two parallel views and can compare.

If neither key is set, the AI layer is fully disabled and the pipeline
still produces complete data and exports.
"""

from __future__ import annotations
import json
import logging
import os
from typing import Iterable, Optional, Literal, cast

from .models import DataPoint, METRICS

log = logging.getLogger("ai_layer")

Provider = Literal["anthropic", "gemini"]
PROVIDER_ORDER: tuple[Provider, ...] = ("anthropic", "gemini")


def _normalize_provider_name(name: str) -> Optional[Provider]:
    n = str(name or "").strip().lower()
    if n in {"anthropic", "claude"}:
        return "anthropic"
    if n in {"gemini", "google", "google_gemini"}:
        return "gemini"
    return None


# ── Provider clients ───────────────────────────────────────────────────────


def _anthropic_client():
    """Return an Anthropic client, or None if key missing or SDK unavailable."""
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not key or key.startswith("sk-ant-...") or len(key) < 20:
        return None
    try:
        from anthropic import Anthropic
        return Anthropic(api_key=key)
    except ImportError:
        log.warning("anthropic package not installed; Anthropic backend disabled")
        return None


def _gemini_client():
    """Return a Gemini client, or None if key missing or SDK unavailable."""
    key = os.environ.get("GOOGLE_API_KEY", "").strip()
    if not key or len(key) < 20:
        return None
    try:
        from google import genai
        return genai.Client(api_key=key)
    except ImportError:
        log.warning("google-genai not installed; Gemini backend disabled")
        return None


# Backwards compat: existing call sites use _client() — keep it pointing to
# Anthropic so nothing breaks if I missed a spot.
def _client():
    return _anthropic_client()


def provider_is_configured(provider: str) -> bool:
    """True when a provider has a configured key and importable SDK."""
    normalized = _normalize_provider_name(provider)
    if normalized == "anthropic":
        return _anthropic_client() is not None
    if normalized == "gemini":
        return _gemini_client() is not None
    return False


def available_providers() -> list[Provider]:
    """Return providers with a working configured key, in stable order."""
    return [p for p in PROVIDER_ORDER if provider_is_configured(p)]


def select_providers(requested: Optional[Iterable[str]] = None) -> list[Provider]:
    """Resolve manually selected AI providers.

    - requested=None: use AI_ENABLED_PROVIDERS env var if set, otherwise all
      configured providers.
    - requested=[]: explicit no-AI selection.
    - invalid or unconfigured providers are ignored rather than crashing the run.
    """
    if requested is None:
        env_val = os.environ.get("AI_ENABLED_PROVIDERS", "").strip()
        if env_val:
            requested_names = [x.strip() for x in env_val.replace(";", ",").split(",") if x.strip()]
        else:
            return available_providers()
    else:
        requested_names = list(requested)

    seen: set[Provider] = set()
    out: list[Provider] = []
    for raw in requested_names:
        normalized = _normalize_provider_name(raw)
        if not normalized or normalized in seen:
            continue
        if provider_is_configured(normalized):
            out.append(cast(Provider, normalized))
            seen.add(cast(Provider, normalized))
    return out


def _web_search_enabled(provider: Provider) -> bool:
    """Whether review/quality prompts may use live web corroboration.

    Default is on because this layer does not overwrite values; it only flags
    evidence quality. Disable with AI_AUDIT_WEB_SEARCH=0. For Gemini, also honor
    GOOGLE_ENABLE_SEARCH_GROUNDING=0.
    """
    if os.environ.get("AI_AUDIT_WEB_SEARCH", "1").strip().lower() in {"0", "false", "no"}:
        return False
    if provider == "gemini" and os.environ.get("GOOGLE_ENABLE_SEARCH_GROUNDING", "1").strip().lower() in {"0", "false", "no"}:
        return False
    return True


def _call_llm(provider: Provider, prompt: str, *, max_tokens: int = 2000, use_web_search: bool = False) -> str:
    """Make a single text-completion call to the given provider.  Returns
    the response text, or raises on failure (caller handles)."""
    if provider == "anthropic":
        client = _anthropic_client()
        if client is None:
            raise RuntimeError("Anthropic backend not configured")
        model = os.environ.get("ANTHROPIC_AUDIT_MODEL") or os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-6")
        kwargs = {
            "model": model,
            "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": prompt}],
        }
        if use_web_search:
            kwargs["tools"] = [{"type": "web_search_20250305", "name": "web_search"}]
        try:
            msg = client.messages.create(**kwargs)
        except Exception:
            if use_web_search:
                kwargs.pop("tools", None)
                msg = client.messages.create(**kwargs)
            else:
                raise
        return "".join(
            b.text for b in msg.content if getattr(b, "type", None) == "text"
        ).strip()

    elif provider == "gemini":
        client = _gemini_client()
        if client is None:
            raise RuntimeError("Gemini backend not configured")
        model = os.environ.get("GOOGLE_GEMINI_MODEL") or os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
        if use_web_search:
            try:
                from google.genai import types
                config = types.GenerateContentConfig(
                    tools=[types.Tool(google_search=types.GoogleSearch())]
                )
                resp = client.models.generate_content(
                    model=model,
                    contents=prompt,
                    config=config,
                )
                return (resp.text or "").strip()
            except Exception:
                log.info("Gemini review grounding unavailable; retrying without Google Search")
        resp = client.models.generate_content(
            model=model,
            contents=prompt,
        )
        return (resp.text or "").strip()

    raise ValueError(f"Unknown provider: {provider}")


def verify(
    datapoints: list[DataPoint],
    *,
    provider: Provider = "anthropic",
) -> Optional[str]:
    """Audit values and gaps with an AI reviewer.

    The AI is deliberately a review layer: it can flag suspicious values and
    explain missing data, but it does not modify structured results.
    """
    if provider == "anthropic" and not _anthropic_client():
        return None
    if provider == "gemini" and not _gemini_client():
        return None

    rows = []
    for dp in datapoints:
        meta = METRICS.get(dp.metric, {})
        rows.append({
            "company": dp.company,
            "metric": dp.metric,
            "label": meta.get("label", dp.metric),
            "value": dp.value,
            "unit": dp.unit,
            "year": dp.year,
            "ok": dp.ok,
            "status": dp.evidence_status() if hasattr(dp, "evidence_status") else None,
            "source_type": dp.inferred_source_type() if hasattr(dp, "inferred_source_type") else None,
            "source_name": dp.source_name,
            "confidence": dp.confidence_score,
            "notes": dp.notes,
            "error_reason": (dp.error or {}).get("reason") if dp.error else None,
        })
    if not rows:
        return None

    range_block = "\n".join(
        f"- {meta['label']} ({key}): expected {meta['expected_range']}, "
        f"plausible {meta['plausible_min']}-{meta['plausible_max']} {meta['unit']}"
        for key, meta in METRICS.items()
        if any(dp.metric == key for dp in datapoints)
    )

    prompt = f"""You are auditing a freshly compiled benchmark of US electric/gas utilities for a regulated-industry audience. Catch values that look wrong, explain material gaps, and distinguish verified structured-source values from AI candidates.

Rules:
- Do not invent replacement values.
- Do not upgrade an AI Candidate to Verified.
- Treat missing data with a specific reason as useful audit information, not just a blank.
- Prioritize source quality: government/regulatory structured sources, then official filings, then IRS/990, then company CSR/ESG reports, then official company website pages, then AI candidates.

Expected ranges:
{range_block}

Compiled rows:
{json.dumps(rows, indent=2, default=str)}

Structural context that is NOT an error:
- Integrated generators legitimately emit much more Scope 1 CO2 than pure distributors.
- Charitable Giving from ProPublica is the FOUNDATION 990-PF slice only, not total corporate giving.
- Custom metrics and AI candidate values should be reviewed, not automatically rejected.

Write 2-4 sentences summarizing data quality, then list specific values/gaps you would flag for review with a one-line reason each. Keep it concise."""

    try:
        return _call_llm(provider, prompt, max_tokens=2200, use_web_search=_web_search_enabled(provider))
    except Exception as e:
        log.warning("AI verify (%s) failed: %s", provider, e)
        return f"(AI verification failed [{provider}]: {e})"


def generate_insights(
    datapoints: list[DataPoint],
    audit: Optional[str] = None,
    *,
    provider: Provider = "anthropic",
) -> Optional[str]:
    if provider == "anthropic" and not _anthropic_client():
        return None
    if provider == "gemini" and not _gemini_client():
        return None

    summary_rows = []
    for dp in datapoints:
        meta = METRICS.get(dp.metric, {})
        summary_rows.append({
            "company": dp.company,
            "metric": dp.metric,
            "label": meta.get("label", dp.metric),
            "value": dp.value,
            "unit": dp.unit,
            "ok": dp.ok,
            "status": dp.evidence_status() if hasattr(dp, "evidence_status") else None,
            "source_type": dp.inferred_source_type() if hasattr(dp, "inferred_source_type") else None,
            "confidence": dp.confidence_score,
            "reason": (dp.error or {}).get("reason") if dp.error else None,
        })
    if not summary_rows:
        return None

    try:
        from .normalize import calculate_normalized_benchmarks
        normalized = calculate_normalized_benchmarks(datapoints)
    except Exception:
        normalized = []

    prompt = f"""You are a utility-industry strategy analyst writing for a Community Partnerships executive briefing. Below is a benchmark of US electric/gas utilities. Write 4-6 concise insights, each starting with a bolded headline, followed by 1-2 sentences.

Focus on:
- Competitive positioning on operations and philanthropy
- Structural differences, such as integrated generator vs distributor
- Size-normalized philanthropy metrics when available
- Evidence quality: which findings are verified vs AI candidates vs missing
- Clear strategic implications a Community Partnerships VP could act on

Plain English. No preamble. Do not invent values.

Benchmark rows:
{json.dumps(summary_rows, indent=2, default=str)}

Derived normalized metrics:
{json.dumps(normalized[:80], indent=2, default=str)}

{f'Auditor notes: {audit}' if audit else ''}

Return a markdown bullet list. Use **bold** for headlines."""

    try:
        return _call_llm(provider, prompt, max_tokens=2200, use_web_search=_web_search_enabled(provider))
    except Exception as e:
        log.warning("AI insights (%s) failed: %s", provider, e)
        return f"(AI insights failed [{provider}]: {e})"


# ── Quality scan: per-value flags ────────────────────────────────────────────


def apply_cross_source_bonus(datapoints: list[DataPoint]) -> None:
    """Cross-source agreement boost: when an extracted value is corroborated
    by attempts from two or more independent source families AND the
    values agree within 10%, raise the confidence by +0.05 (capped at 0.99).

    This rewards data points where multiple sources independently confirmed
    the number — a signal of correctness much stronger than any single
    source's tier.

    Mutates datapoints in place.  Adds a sentence to the .notes field
    describing the corroboration when applied.
    """
    for dp in datapoints:
        if not dp.ok or dp.value is None or dp.confidence_score is None:
            continue
        # Look at attempts that succeeded with a numeric response and a
        # different source family than the one that produced dp
        primary_source = (dp.source_name or "").split(" ")[0].lower()
        corroborators: list[tuple[str, float]] = []
        for a in dp.attempts:
            if not a.success:
                continue
            other_source = (a.source or "").split(" ")[0].lower()
            if other_source == primary_source or not other_source:
                continue
            # Try to parse a number from the response_preview
            import re
            for m in re.finditer(r"[-+]?\d+(?:\.\d+)?", a.response_preview or ""):
                try:
                    n = float(m.group(0))
                    # Only consider numbers in the same order of magnitude
                    if dp.value > 0 and 0.1 <= (n / dp.value) <= 10:
                        corroborators.append((other_source, n))
                        break
                except ValueError:
                    pass

        # Are any corroborators within 10% of dp.value?
        agreed = [
            (src, n) for src, n in corroborators
            if abs(n - dp.value) / max(abs(dp.value), 1e-9) <= 0.10
        ]
        if agreed:
            old_conf = dp.confidence_score
            dp.confidence_score = min(0.99, old_conf + 0.05)
            sources_agreeing = ", ".join(sorted(set(s for s, _ in agreed)))
            cross_note = (f"Cross-source agreement bonus: corroborated by "
                          f"{sources_agreeing} (Δ ≤ 10%); confidence "
                          f"raised {old_conf:.2f} → {dp.confidence_score:.2f}.")
            dp.notes = ((dp.notes or "") + " | " + cross_note).strip(" |")


def compute_standing(
    datapoints: list[DataPoint], focus_company: str = "Con Edison"
) -> dict[str, dict]:
    """For each metric, compute where the focus company stands vs peers.

    Ranking is metric-specific: low values win for risk/reliability/environment
    metrics such as SAIFI/SAIDI/carbon emissions, while high values win for
    impact/benefit metrics such as foundation giving and community investment.
    """
    from statistics import median
    from .metric_intelligence import metric_context

    standings: dict[str, dict] = {}
    metrics_seen: list[str] = []
    for dp in datapoints:
        if dp.metric not in metrics_seen:
            metrics_seen.append(dp.metric)

    focus_lower = focus_company.lower()

    for metric in metrics_seen:
        ctx = metric_context(metric)
        lower_better = bool(ctx.get("lower_is_better", False))
        label = str(ctx.get("label") or metric)
        unit = str(ctx.get("unit") or "")
        direction = str(ctx.get("direction") or ("lower is better" if lower_better else "higher is better"))
        direction_reason = str(ctx.get("direction_reason") or "")

        # All values for this metric.
        values: list[tuple[str, float]] = []
        focus_dp = None
        for dp in datapoints:
            if dp.metric != metric:
                continue
            if dp.company.lower() == focus_lower:
                focus_dp = dp
            if dp.ok and dp.value is not None:
                values.append((dp.company, float(dp.value)))

        if not values:
            standings[metric] = {
                "focus_value": None, "rank": None, "of_total": 0,
                "peer_median": None, "peer_average": None,
                "best": None, "worst": None, "vs_median_pct": None,
                "better_than_median_pct": None,
                "vs_median_text": None,
                "direction": direction,
                "direction_reason": direction_reason,
                "verdict": "No data",
                "narrative": f"No {label} values were retrieved for any company in this run.",
            }
            continue

        # Sort best first (smallest if lower is better, largest otherwise).
        values_sorted = sorted(values, key=lambda x: x[1], reverse=not lower_better)
        n = len(values_sorted)

        focus_value = float(focus_dp.value) if (focus_dp and focus_dp.ok and focus_dp.value is not None) else None
        rank = None
        if focus_value is not None:
            for i, (c, _v) in enumerate(values_sorted, 1):
                if c.lower() == focus_lower:
                    rank = i
                    break

        # Peer-only stats exclude the focus company.
        peer_vals = [v for c, v in values_sorted if c.lower() != focus_lower]
        peer_median = median(peer_vals) if peer_vals else None
        peer_average = (sum(peer_vals) / len(peer_vals)) if peer_vals else None

        # Raw difference says where the value sits numerically.  Directional
        # difference says whether that is good or bad. Positive directional
        # percent always means "better than peer median".
        vs_median_pct = None
        better_than_median_pct = None
        vs_median_text = None
        if focus_value is not None and peer_median not in (None, 0):
            vs_median_pct = ((focus_value - peer_median) / peer_median) * 100.0
            if lower_better:
                better_than_median_pct = ((peer_median - focus_value) / peer_median) * 100.0
            else:
                better_than_median_pct = vs_median_pct
            if better_than_median_pct > 0:
                vs_median_text = f"{abs(better_than_median_pct):.0f}% better than peer median"
            elif better_than_median_pct < 0:
                vs_median_text = f"{abs(better_than_median_pct):.0f}% worse than peer median"
            else:
                vs_median_text = "equal to peer median"

        # Verdict.
        verdict = "No data"
        narrative = ""
        if focus_value is None:
            verdict = "No data"
            narrative = f"{focus_company} has no value for {label}."
        elif n == 1:
            verdict = "Only data point"
            narrative = f"{focus_company} is the only company with a value for {label}."
        elif rank == 1:
            verdict = "Top performer"
            narrative = (
                f"{focus_company} ranks #1 of {n} on {label} "
                f"({focus_value:g} {unit}). For this metric, {direction}; "
                f"Con Edison has the {'lowest' if lower_better else 'highest'} value in the peer set."
            )
        elif rank == n:
            verdict = "Lowest"
            narrative = (
                f"{focus_company} ranks last (#{n} of {n}) on {label} "
                f"({focus_value:g} {unit}). For this metric, {direction}. "
                f"Peer leader: {values_sorted[0][0]} at {values_sorted[0][1]:g} {unit}."
            )
        else:
            if better_than_median_pct is None:
                verdict = "Above median" if rank <= max(1, n // 2) else "Below median"
            elif better_than_median_pct > 0:
                verdict = "Above median"
            elif better_than_median_pct < 0:
                verdict = "Below median"
            else:
                verdict = "Median"
            ratio_text = f" — {vs_median_text}" if vs_median_text else ""
            narrative = (
                f"{focus_company} ranks #{rank} of {n} on {label} "
                f"({focus_value:g} {unit}); {direction}{ratio_text}."
            )

        standings[metric] = {
            "focus_value": focus_value,
            "rank": rank,
            "of_total": n,
            "peer_median": peer_median,
            "peer_average": peer_average,
            "best": values_sorted[0] if values_sorted else None,
            "worst": values_sorted[-1] if values_sorted else None,
            "vs_median_pct": vs_median_pct,
            "better_than_median_pct": better_than_median_pct,
            "vs_median_text": vs_median_text,
            "direction": direction,
            "direction_reason": direction_reason,
            "verdict": verdict,
            "narrative": narrative,
        }

    return standings


def _median(values: list[float]) -> Optional[float]:
    if not values:
        return None
    vals = sorted(values)
    n = len(vals)
    mid = n // 2
    if n % 2:
        return vals[mid]
    return (vals[mid - 1] + vals[mid]) / 2.0


def _deterministic_value_audit(
    dp: DataPoint,
    peer_values: dict[str, list[float]],
) -> Optional[dict[str, str]]:
    """Hard-coded second-pass checks that run for every successful value.

    These checks are intentionally independent of confidence score.  A high
    confidence score means the source tier is strong; it does not prove the
    extraction picked the right table cell, unit, scope, or year.
    """
    if not dp.ok or dp.value is None:
        return None

    try:
        value = float(dp.value)
    except (TypeError, ValueError):
        return {"flag": "🚩", "reason": "Value is not numeric after extraction; review parser output."}

    meta = METRICS.get(dp.metric, {})
    label = meta.get("label", dp.metric)
    unit = str(dp.unit or meta.get("unit", ""))
    notes_text = f"{dp.source_name or ''} {dp.source_url or ''} {dp.notes or ''}".lower()

    plausible_min = meta.get("plausible_min")
    plausible_max = meta.get("plausible_max")
    if plausible_min is not None and value < float(plausible_min):
        return {
            "flag": "🚩",
            "reason": (
                f"{label} value {value:g} {unit} is below the configured plausible minimum "
                f"({plausible_min:g} {unit}); likely unit/scope extraction error even if source confidence is high."
            ),
        }
    if plausible_max is not None and value > float(plausible_max):
        return {
            "flag": "🚩",
            "reason": (
                f"{label} value {value:g} {unit} is above the configured plausible maximum "
                f"({plausible_max:g} {unit}); likely unit/scope extraction error even if source confidence is high."
            ),
        }

    if value < 0 and dp.metric not in {"vs_peer_median_pct"}:
        return {"flag": "🚩", "reason": f"{label} should not be negative; review unit/sign extraction."}

    # Year bleeding into value column: common in PDF/table extraction.  Avoid
    # false positives for large count metrics where 2024 could be a plausible count.
    year_like_metrics_ok = {"customers_served", "num_grants", "volunteer_hours"}
    if dp.metric not in year_like_metrics_ok and 1990 <= round(value) <= 2035 and abs(value - round(value)) < 1e-9:
        return {
            "flag": "🚩",
            "reason": (
                f"{label} value equals {int(round(value))}, which looks like a reporting year rather than the metric value."
            ),
        }

    # Scope 1 carbon needs special treatment because eGRID covers owned generation
    # while distributors disclose fugitive gas/fleet/building Scope 1 in CSR reports.
    if dp.metric == "carbon_emissions":
        integrated = None
        try:
            from extractors.company_resolver import resolve_company
            c = resolve_company(dp.company)
            integrated = bool(c.is_integrated_generator) if c else None
        except Exception:
            integrated = None

        if integrated is None:
            company_norm = (dp.company or "").lower()
            tnd_keywords = (
                "national grid", "con edison", "consolidated edison", "eversource",
                "pseg", "public service enterprise", "orange and rockland",
            )
            generator_keywords = ("duke", "southern company", "pg&e", "pacific gas and electric")
            if any(k in company_norm for k in tnd_keywords):
                integrated = False
            elif any(k in company_norm for k in generator_keywords):
                integrated = True

        if integrated is True and value < 1.0:
            return {
                "flag": "🚩",
                "reason": (
                    f"Scope 1 carbon {value:g} M MT CO2e is suspiciously low for an integrated generator. "
                    "Check whether tons were converted twice or only a small non-generation slice was captured."
                ),
            }
        if integrated is False and 0 < value < 0.02:
            return {
                "flag": "🚩",
                "reason": (
                    f"Scope 1 carbon {value:g} M MT CO2e is suspiciously tiny for a major T&D/gas utility. "
                    "This often means the extractor captured a subcategory or converted metric tons to million tons twice; corroborate with the CSR/ESG total."
                ),
            }
        if integrated is False and "egrid" in notes_text and "csr" not in notes_text and "sustainability" not in notes_text:
            return {
                "flag": "⚠️",
                "reason": (
                    "Carbon value came from generation-oriented eGRID context for a likely T&D/gas distributor. "
                    "Confirm it represents total Scope 1, not only owned-generation emissions."
                ),
            }

    # Percent metrics: table parsers sometimes capture 0.42 when the report means 42%.
    if unit == "%" and 0 < value < 1 and dp.metric in {"renewable_pct"}:
        return {
            "flag": "⚠️",
            "reason": (
                f"{label} is {value:g}%. If the source table stores fractions, this may need to be 42% instead of 0.42%."
            ),
        }

    # Peer outlier pass for all successful values, with conservative exclusions
    # where scale is inherently the metric (revenue, customer count, line miles).
    peer_exclusions = {"revenue", "customers_served", "transmission_line_miles", "rate_base"}
    peers = [float(v) for v in peer_values.get(dp.metric, []) if v is not None and float(v) > 0 and float(v) != value]
    median = _median(peers) if dp.metric not in peer_exclusions and len(peers) >= 3 else None
    if median and median > 0 and value > 0:
        ratio = value / median
        if ratio >= 5.0 or ratio <= 0.20:
            flag = "🚩" if (dp.confidence_score or 0) < 0.75 else "⚠️"
            return {
                "flag": flag,
                "reason": (
                    f"{label} is {ratio:.1f}x the peer median ({median:g} {unit}). "
                    "Review same-year comparability, scope, and unit before using."
                ),
            }

    return None


def rule_based_flags(datapoints: list[DataPoint]) -> dict[tuple[str, str], dict]:
    """Quick, deterministic flagging that runs without an API key.

    Returns: {(company, metric): {"flag": "✅"|"⚠️"|"🚩"|"ℹ️", "reason": "..."}}

    Calibration philosophy: data from real government APIs and ProPublica is
    almost always correct.  We avoid false-positive flags — a value at 0.50
    confidence from J.D. Power or a CSR PDF is NOT a problem, it's a known
    third-party source.  Only flag 🚩 when something is *wrong*, not just
    "lower-tier".

    Rules:
      🚩  Genuine problems:
          - peer outlier ≥10× the median (likely scale/unit error)
          - confidence < 0.30 (press-release tier — we explicitly distrust)
      ⚠️  Caveats worth knowing:
          - foundation-only when "total" was requested
          - confidence 0.30–0.49 AND value is also peer-outlier 3-10×
      ℹ️  Failures by cause:
          - no value, AI fallback was disabled
          - no value, structural (e.g. company has no eGRID generation)
          - no value, AI tried but failed (credit / API error)
      ✅  Default for any successful value with confidence ≥ 0.50.
    """
    flags: dict[tuple[str, str], dict] = {}

    # Peer medians for outlier detection
    peer_values: dict[str, list[float]] = {}
    for dp in datapoints:
        if dp.ok and dp.value is not None and dp.value > 0:
            peer_values.setdefault(dp.metric, []).append(dp.value)

    for dp in datapoints:
        key = (dp.company, dp.metric)

        # ── Failure cases — distinguish by cause ─────────────────────────────
        # Flag philosophy:
        #   ℹ️ = legitimate "not applicable" — the data doesn't exist for this
        #        company×metric combo (pure distributor for carbon, no public
        #        filings for a company that doesn't file).
        #   🚩 = data exists somewhere but we failed to retrieve it (foundation
        #        on ProPublica wasn't matched, custom metric needs CSR/AI to
        #        find it).
        #   AI suggestions are only added when AI would actually help.
        if not dp.ok:
            reason_text = ((dp.error or {}).get("reason") or "").lower()
            notes_text = (dp.notes or "").lower()

            if dp.metric == "carbon_emissions" and "csr/sustainability scope 1 extraction" in reason_text:
                flags[key] = {
                    "flag": "🚩",
                    "reason": ("eGRID generation emissions are not applicable, but total Scope 1 for "
                               "a distributor may still exist in the CSR/sustainability report "
                               "(fleet and fugitive gas). Refresh the CSR URL or rerun with AI web search."),
                }
            elif "company is not an integrated generator" in reason_text:
                flags[key] = {
                    "flag": "ℹ️",
                    "reason": ("Not applicable to EPA eGRID generation data — this company is a pure "
                               "transmission/distribution utility and does not own generation plants "
                               "tracked in eGRID. For total Scope 1, use CSR/sustainability report data."),
                }
            elif "no SEC CIK" in reason_text or "may not be SEC-registered" in reason_text:
                # Could be UK parent (NG) or non-investor-owned (PSEG LI is a
                # LIPA contractor, not a separate SEC filer).  AI MIGHT find
                # revenue from annual reports or news.
                flags[key] = {
                    "flag": "🚩",
                    "reason": ("No SEC 10-K filings — company may have a foreign "
                               "parent, be a privately-held subsidiary, or be a "
                               "non-IOU public entity. Revenue likely available "
                               "from annual report or parent's filing; enable "
                               "AI fallback to try those sources."),
                }
            elif "could not resolve foundation" in reason_text:
                # Foundation might exist under a different name, OR the
                # company might not have a registered 501(c)(3) foundation
                # at all (giving via direct corporate budget instead).
                flags[key] = {
                    "flag": "🚩",
                    "reason": ("Foundation not found on ProPublica. Either the "
                               "company has no 501(c)(3) corporate foundation "
                               "(gives directly from operating budget — common for "
                               "smaller utilities), or the foundation uses a "
                               "different legal name. AI fallback can search CSR "
                               "reports and press releases for this."),
                }
            elif ("ai fallback is disabled" in reason_text or
                  "could not be auto-matched" in reason_text or
                  "matched to" in reason_text):
                # Custom metric situation
                flags[key] = {
                    "flag": "🚩",
                    "reason": ("Custom metric — value likely exists in a CSR/"
                               "sustainability report or company news but no "
                               "automated extractor could find it. AI fallback "
                               "(Anthropic API key) would search the web for it."),
                }
            elif "credit balance" in reason_text or "credit balance" in notes_text:
                flags[key] = {
                    "flag": "🚩",
                    "reason": ("AI fallback failed — Anthropic API credit is $0. "
                               "Add billing at console.anthropic.com to enable, "
                               "or remove ANTHROPIC_API_KEY from secrets."),
                }
            elif "csr_url" in notes_text or "no csr url on file" in notes_text:
                # CSR URL not in the registry — would need manual config OR AI
                flags[key] = {
                    "flag": "🚩",
                    "reason": ("No CSR report URL configured for this company. "
                               "Add one to extractors/csr_report.py CSR_URL_HINTS, "
                               "or enable AI fallback to find values via web search."),
                }
            elif ("ai fallback failed across all providers" in reason_text
                  or "ai fallback failed across all providers" in notes_text):
                # Both Anthropic and Gemini were tried and both failed.
                # Show the combined reason so the user sees which provider
                # said what.
                combined = reason_text if "all providers" in reason_text else notes_text
                # Strip the lead-in
                idx = combined.lower().find("ai fallback failed across all providers")
                detail = combined[idx:].split("—", 1)[-1].strip() if idx >= 0 else combined
                flags[key] = {
                    "flag": "🚩",
                    "reason": (f"Both AI providers failed — {detail[:250]}. "
                               "If only Anthropic was tried, set GOOGLE_API_KEY "
                               "in Streamlit secrets to add a free Gemini fallback."),
                }
            elif "ai fallback api call failed" in notes_text or "ai fallback api call failed" in reason_text:
                # Pull the actual API error out of the notes string.
                # Notes look like: "AiFallback: AI fallback API call failed: <real error>"
                actual_error = ""
                for source_str in (notes_text, reason_text):
                    if "ai fallback api call failed:" in source_str:
                        idx = source_str.index("ai fallback api call failed:")
                        actual_error = source_str[idx + len("ai fallback api call failed:"):].strip()
                        # Truncate long error messages
                        actual_error = actual_error.split(" | ")[0][:240]
                        break
                # Detect which provider this was (look for [Claude] or [Gemini]
                # in the source_name or attempts)
                provider_label = "Anthropic"
                if "[gemini]" in (notes_text + reason_text):
                    provider_label = "Gemini"
                if "model:" in actual_error and "not_found" in actual_error:
                    msg = (f"{provider_label} failed — model name not recognized. "
                           f"Raw error: {actual_error}")
                elif "credit balance" in actual_error or "billing" in actual_error:
                    msg = (f"{provider_label} failed — API credit is $0. "
                           "Add billing or set GOOGLE_API_KEY for free Gemini fallback.")
                elif "invalid x-api-key" in actual_error or "401" in actual_error:
                    msg = (f"{provider_label} failed — invalid API key. Generate "
                           "a fresh one and update Streamlit secrets.")
                elif "rate" in actual_error and "limit" in actual_error:
                    msg = (f"{provider_label} failed — hit rate limit. "
                           "Wait a minute and re-run, OR set GOOGLE_API_KEY in "
                           "Streamlit secrets so the tool can fall through to "
                           "Gemini's free tier (1500 req/day) when Anthropic "
                           "rate-limits.")
                elif "quota" in actual_error.lower():
                    msg = (f"{provider_label} failed — daily quota exhausted. "
                           "Add the other provider's key for redundancy.")
                else:
                    msg = f"{provider_label} failed: {actual_error or '(unknown error)'}"
                flags[key] = {"flag": "🚩", "reason": msg}
            else:
                # Generic failure — the structured extractor was tried and
                # came back empty. Probably retrievable with a different
                # source or AI fallback.
                flags[key] = {
                    "flag": "🚩",
                    "reason": ((dp.error or {}).get("reason") or "no value extracted")[:240],
                }
            continue

        # ── Successful values: default to ✅, downgrade only when warranted ─
        c = dp.confidence_score or 0
        notes_lower = (dp.notes or "").lower()
        status = dp.evidence_status() if hasattr(dp, "evidence_status") else ""

        deterministic_audit = _deterministic_value_audit(dp, peer_values)
        if deterministic_audit:
            flags[key] = deterministic_audit
            continue

        if status == "AI Candidate":
            has_source_evidence = bool(dp.source_url) and bool(dp.snippet or dp.page or dp.table)
            if c >= 0.60 and has_source_evidence:
                flags[key] = {
                    "flag": "✅",
                    "reason": ("AI second-chance candidate includes source evidence and is plausible. "
                               "Kept separate from Verified structured-source values."),
                }
            else:
                flags[key] = {
                    "flag": "⚠️",
                    "reason": ("AI second-chance candidate — source details should be reviewed "
                               "before executive use. AI does not overwrite verified structured data."),
                }
            continue

        # Validator-warning case: value was returned but flagged as outside
        # plausible range.  Always 🚩 with a clear explanation.
        if "value outside plausible range" in notes_lower:
            flags[key] = {
                "flag": "🚩",
                "reason": (f"Value passed through but is outside plausible range "
                           f"for this metric — review before using. "
                           f"Confidence {c:.2f}."),
            }
            continue

        # Untrusted source tier (DitchCarbon, data brokers, etc.)
        if c <= 0.25:
            flags[key] = {
                "flag": "🚩",
                "reason": (f"Very low confidence ({c:.2f}) — value from "
                           f"unverified third-party aggregator or data broker. "
                           f"Cross-check before using."),
            }
            continue

        # Press-release tier — distrust enough to flag
        if c <= 0.35:
            flags[key] = {
                "flag": "🚩",
                "reason": f"low confidence ({c:.2f}) — press release / news only, cross-check before using",
            }
            continue

        # Peer-outlier check.  Skip metrics where structural variance is huge
        # (carbon_emissions: integrated generator vs distributor; revenue:
        # parent vs sub varies hugely).
        outlier_skip = ("carbon_emissions", "revenue", "renewable_pct")
        is_outlier = False
        outlier_ratio = 0.0
        outlier_median = 0.0
        if dp.metric not in outlier_skip:
            peers = [v for v in peer_values.get(dp.metric, []) if v != dp.value]
            if len(peers) >= 3:   # need at least 3 peers for stable median
                peers.sort()
                median = peers[len(peers) // 2]
                if median > 0:
                    ratio = dp.value / median
                    # Only flag truly extreme outliers (10×) — real philanthropy
                    # at large utilities legitimately spans an order of magnitude
                    if ratio >= 10.0 or (0 < ratio <= 0.1):
                        is_outlier = True
                        outlier_ratio = ratio
                        outlier_median = median

        if is_outlier and c < 0.50:
            flags[key] = {
                "flag": "🚩",
                "reason": (f"extreme outlier: {dp.value} is {outlier_ratio:.1f}× "
                           f"peer median ({outlier_median:g}) AND low confidence"),
            }
            continue

        if is_outlier:
            flags[key] = {
                "flag": "⚠️",
                "reason": (f"value is {outlier_ratio:.1f}× peer median "
                           f"({outlier_median:g}) — verify it's the same scope/unit"),
            }
            continue

        # "Foundation only" caveat for charitable_giving
        if dp.metric == "charitable_giving" and "foundation" in notes_lower and "only" in notes_lower:
            flags[key] = {
                "flag": "⚠️",
                "reason": ("only the foundation 990-PF slice — does not include "
                           "direct corporate giving, energy assistance, or in-kind"),
            }
            continue

        # Default: looks fine
        flags[key] = {"flag": "✅", "reason": f"confidence {c:.2f}, no concerns"}

    return flags


def ai_quality_scan(
    datapoints: list[DataPoint],
    *,
    provider: Optional[Provider] = None,
) -> Optional[dict[tuple[str, str], dict]]:
    """AI-powered per-value quality scan.

    This audits every row after compilation, including values that already have
    high confidence.  Confidence measures source tier; this pass checks whether
    the extracted value/scope/unit/year actually makes sense.
    """
    if provider is None:
        providers = select_providers()
        if not providers:
            return None
        provider = providers[0]
    if provider == "anthropic" and not _anthropic_client():
        return None
    if provider == "gemini" and not _gemini_client():
        return None

    rows = []
    for dp in datapoints:
        meta = METRICS.get(dp.metric, {})
        rows.append({
            "company": dp.company,
            "metric": dp.metric,
            "label": meta.get("label", dp.metric),
            "value": dp.value,
            "unit": dp.unit,
            "year": dp.year,
            "ok": dp.ok,
            "status": dp.evidence_status() if hasattr(dp, "evidence_status") else None,
            "source_type": dp.inferred_source_type() if hasattr(dp, "inferred_source_type") else None,
            "source": dp.source_name,
            "confidence": dp.confidence_score,
            "expected_range": meta.get("expected_range", ""),
            "error_reason": (dp.error or {}).get("reason") if dp.error else None,
            "notes": dp.notes,
        })
    if not rows:
        return None

    prompt = f"""You are an experienced utility-industry data analyst auditing a freshly compiled benchmark after all extraction has finished. Be skeptical, but do not over-flag official government data.

For EACH row below, decide if the value or missing-data explanation looks correct. Audit every row even when confidence is high; high confidence only means the source tier is strong, not that the parser captured the right unit/scope/year.

Output a single JSON object: a map keyed by "company||metric" (use double-pipe), value is {{"flag": "✅"|"⚠️"|"🚩", "reason": "<one short sentence>"}}.

Use:
  ✅  Value looks correct, or missing-data reason is legitimate/not applicable.
  ⚠️  Value is plausible but has a caveat: weak/partial AI evidence, partial coverage, dated source, methodology mismatch, or foundation-only when total giving might be implied.
  🚩  Value looks wrong or the gap is materially fixable: order-of-magnitude error, unit confusion, year bleeding into value field, implausible outlier, custom metric without sufficient evidence, or missing identifier that should be added to registry.

Important constraints:
- AI is a second-chance review/corroboration layer. Do not suggest overwriting structured-source values.
- Do not invent replacement numbers.
- Government/regulatory structured values should usually be ✅ unless the unit/range is clearly wrong.
- AI Candidate values may be ✅ for flagging if they include a source URL plus page/table/snippet evidence and the value is plausible; keep their status as AI Candidate in the table. Use ⚠️ only when evidence is weak, dated, partial, or methodology-limited.
- Official company website pages can corroborate community/ESG metrics, but label them as company self-reported evidence; verify the page is dated and the snippet supports the exact value/unit.
- For Scope 1 carbon: eGRID is valid for owned generation, but pure T&D/gas distributors may still have fleet/fugitive gas Scope 1 in sustainability reports. Missing eGRID generation alone is not a complete answer for total Scope 1. Values below about 0.02 M MT CO2e for a large gas/T&D utility are suspicious and may reflect a subcategory or double conversion.
- For every successful value, explicitly check: plausible magnitude for the company, same-year comparability, unit scale ($M vs $B, tons vs M MT, percent vs fraction), and whether a year was accidentally captured as the value.

Reference ranges:
- Revenue: $5-60B for large IOUs
- Foundation grants paid: $0.1-20M
- Foundation assets: $5-150M
- Carbon Emissions Scope 1: pure distributors often <1 M MT CO2e from fleet/fugitive gas; integrated generators can be 10-120+ M MT CO2e
- Customer satisfaction: 45-80 / 100
- Renewable %: 5-60%
- SAIDI: 50-300 min/yr
- SAIFI: 0.5-2.5 interruptions/customer
- CAIDI: 60-180 min/interruption

Rows to audit:
{json.dumps(rows, indent=2, default=str)}

Return ONLY the JSON object. No prose. No markdown fences."""

    try:
        text = _call_llm(provider, prompt, max_tokens=3200, use_web_search=_web_search_enabled(provider))
    except Exception as e:
        log.warning("AI quality_scan (%s) failed: %s", provider, e)
        return None

    import re
    cleaned = re.sub(r"^```json\s*|```$", "", text, flags=re.MULTILINE).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end < 0:
        return None
    try:
        raw = json.loads(cleaned[start:end + 1])
    except json.JSONDecodeError as e:
        log.warning("AI quality_scan returned invalid JSON: %s", e)
        return None

    out: dict[tuple[str, str], dict] = {}
    for k, v in raw.items():
        if "||" not in k or not isinstance(v, dict):
            continue
        company, metric = k.split("||", 1)
        flag = v.get("flag", "")
        if flag not in ("✅", "⚠️", "🚩"):
            continue
        out[(company, metric)] = {
            "flag": flag,
            "reason": str(v.get("reason", ""))[:300],
        }
    return out


def merged_flags(
    datapoints: list[DataPoint],
    *,
    providers: Optional[Iterable[str]] = None,
) -> dict[tuple[str, str], dict]:
    """Combine deterministic flags with one or more selected AI scans.

    Selected AI providers are manual: pass ["anthropic"], ["gemini"], both,
    or [] to disable.  If providers=None, the AI_ENABLED_PROVIDERS environment
    variable is honored, otherwise all configured providers are used.

    AI can increase severity (✅ -> ⚠️/🚩, ⚠️ -> 🚩), but it never overwrites a
    deterministic hard-coded concern.  AI feedback is now preserved even when
    AI agrees that a high-confidence value is OK, so the UI/Excel flag_reason
    can show both: "confidence is good" plus the AI analyst comment.
    """
    rules = rule_based_flags(datapoints)
    chosen = select_providers(providers)

    severity = {"🚩": 3, "⚠️": 2, "ℹ️": 1, "✅": 1}
    ai_best: dict[tuple[str, str], dict] = {}

    def _append_reason(left: str | None, right: str | None, limit: int = 1200) -> str:
        parts: list[str] = []
        for part in (left, right):
            text = str(part or "").strip()
            if text and text not in parts:
                parts.append(text)
        return " | ".join(parts)[:limit]

    for provider in chosen:
        scan = ai_quality_scan(datapoints, provider=provider) or {}
        for key, result in scan.items():
            flag = result.get("flag")
            if flag not in severity:
                continue
            provider_reason = f"AI[{provider}]: {result.get('reason', '')}"
            candidate = {"flag": flag, "reason": provider_reason}
            existing = ai_best.get(key)
            if existing is None or severity[flag] > severity[existing["flag"]]:
                # Keep lower-severity provider feedback too when replacing it
                # with a higher-severity provider finding.
                if existing and existing.get("reason"):
                    candidate["reason"] = _append_reason(existing["reason"], candidate["reason"])
                ai_best[key] = candidate
            elif severity[flag] == severity[existing["flag"]]:
                existing["reason"] = _append_reason(existing.get("reason"), provider_reason)
            else:
                # Existing AI result is more severe, but still keep this
                # provider's OK/caveat comment for transparency.
                existing["reason"] = _append_reason(existing.get("reason"), provider_reason)

    merged: dict[tuple[str, str], dict] = {}
    for key in set(rules) | set(ai_best):
        r = rules.get(key)
        a = ai_best.get(key)
        if r and a:
            rule_flag = r.get("flag", "✅")
            ai_flag = a.get("flag", "✅")
            if severity[ai_flag] > severity[rule_flag]:
                merged[key] = {
                    "flag": ai_flag,
                    "reason": _append_reason(r.get("reason"), a.get("reason")),
                }
            else:
                # Deterministic severity wins ties and higher-severity rule
                # findings, but the AI feedback is still appended.
                merged[key] = {
                    "flag": rule_flag,
                    "reason": _append_reason(r.get("reason"), a.get("reason")),
                }
        else:
            merged[key] = a or r
    return merged

