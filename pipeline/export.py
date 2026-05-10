"""
Excel + CSV export.

The Excel workbook is the artifact a Community Partnerships analyst hands to
their VP.  It needs to look professional and be navigable without the analyst
having to explain every column.

Sheets:
  - Cover            single-page brief: companies, metrics, coverage, top insights
  - Summary          short executive summary and data-quality readout
  - Benchmark        wide table — companies × metrics, formatted values
  - Per metric       one block per metric: clear label, every company, source
  - Failures & gaps  null cells with plain-English explanations
  - Evidence         source/evidence status for every value and failure
  - Company Website Evidence company self-reported official website/report rows
  - Normalized metrics derived per-customer and percent-of-revenue rows
  - Data Dictionary  metric definitions and units
  - Benchmark Unit Glossary clean unit/direction reference for analysts
  - Source Priority  source hierarchy used by the tool
  - AI Audit         AI-generated audit + insights, formatted for reading
  - Attempts log     full HTTP audit trail (hidden by default)
"""

from __future__ import annotations
import re
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Optional

import pandas as pd

from .models import DataPoint, METRICS
from .normalize import calculate_normalized_benchmarks, NORMALIZED_METRICS
from .metric_intelligence import metric_context
from .source_policy import SOURCE_PRIORITY
from .company_website import collect_company_website_evidence


# ── Excel-safe sanitization ────────────────────────────────────────────────
_ILLEGAL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _sanitize_for_excel(value: Any) -> Any:
    if isinstance(value, str):
        cleaned = _ILLEGAL_CHARS_RE.sub("", value)
        if len(cleaned) > 32700:
            cleaned = cleaned[:32700] + "…[truncated]"
        return cleaned
    return value


def _sanitize_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df
    out = df.copy()
    for col in out.columns:
        if pd.api.types.is_numeric_dtype(out[col]) or pd.api.types.is_bool_dtype(out[col]):
            continue
        out[col] = out[col].map(_sanitize_for_excel)
    return out


# ── CSV ────────────────────────────────────────────────────────────────────


def to_dataframe(datapoints: Iterable[DataPoint]) -> pd.DataFrame:
    return pd.DataFrame([dp.to_flat_row() for dp in datapoints])


def to_csv(datapoints: Iterable[DataPoint], path: str | Path) -> Path:
    path = Path(path)
    df = to_dataframe(datapoints)
    df.to_csv(path, index=False)
    return path


# ── Styling palette ─────────────────────────────────────────────────────────
# Used consistently across every sheet for a polished look.

PALETTE = {
    "primary":      "1F4E79",   # Con Edison-ish dark blue (header bar)
    "primary_text": "FFFFFF",
    "accent":       "2E75B6",
    "subtle":       "F2F6FA",   # zebra stripe (very light blue)
    "border":       "BFBFBF",
    "good":         "C6EFCE",
    "good_text":    "006100",
    "warn":         "FFEB9C",
    "warn_text":    "9C5700",
    "bad":          "FFC7CE",
    "bad_text":     "9C0006",
    "info":         "DDEBF7",
    "muted":        "808080",
}


def _styles():
    """Pre-built openpyxl style objects (computed once at import)."""
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    thin = Side(border_style="thin", color=PALETTE["border"])
    return {
        "border":         Border(left=thin, right=thin, top=thin, bottom=thin),
        "header_fill":    PatternFill(start_color=PALETTE["primary"],
                                      end_color=PALETTE["primary"],
                                      fill_type="solid"),
        "header_font":    Font(name="Calibri", size=11, bold=True,
                               color=PALETTE["primary_text"]),
        "header_align":   Alignment(horizontal="left", vertical="center",
                                    wrap_text=True),
        "title_font":     Font(name="Calibri", size=18, bold=True,
                               color=PALETTE["primary"]),
        "subtitle_font":  Font(name="Calibri", size=11, italic=True,
                               color=PALETTE["muted"]),
        "section_font":   Font(name="Calibri", size=13, bold=True,
                               color=PALETTE["primary"]),
        "label_font":     Font(name="Calibri", size=10, bold=True),
        "body_font":      Font(name="Calibri", size=10),
        "body_align":     Alignment(vertical="top", wrap_text=True),
        "zebra_fill":     PatternFill(start_color=PALETTE["subtle"],
                                      end_color=PALETTE["subtle"],
                                      fill_type="solid"),
        "good_fill":      PatternFill(start_color=PALETTE["good"],
                                      end_color=PALETTE["good"],
                                      fill_type="solid"),
        "warn_fill":      PatternFill(start_color=PALETTE["warn"],
                                      end_color=PALETTE["warn"],
                                      fill_type="solid"),
        "bad_fill":       PatternFill(start_color=PALETTE["bad"],
                                      end_color=PALETTE["bad"],
                                      fill_type="solid"),
        "info_fill":      PatternFill(start_color=PALETTE["info"],
                                      end_color=PALETTE["info"],
                                      fill_type="solid"),
    }


# ── Per-metric formatting ──────────────────────────────────────────────────


def _number_format_for(unit: str) -> str:
    """Excel format string for a given unit."""
    return {
        "$B":         '"$"#,##0.00"B"',
        "$M":         '"$"#,##0.00"M"',
        "%":          "0.0%",
        "/100":       "0.0",
        "M MT CO2e":  "0.000",
        "M MT CO2":   "0.00",
        "min/yr":     "#,##0",
        "min/interruption": "#,##0",
        "interruptions/customer": "0.00",
        "customers":  "#,##0",
        "$/customer": '"$"#,##0.00',
        "% of revenue": "0.000%",
        "hrs/yr":     "#,##0",
        "grants":     "#,##0",
    }.get(unit, "#,##0.00")


def _value_for_excel(value, unit: str):
    """Adjust value to match the unit's expected display.  E.g. % is stored
    as a fraction (0.42 not 42) so '%' format prints '42.0%' correctly."""
    if value is None:
        return None
    if unit == "%":
        # If the value is already 0–1, leave it; if 0–100, divide
        try:
            return float(value) / 100 if float(value) > 1 else float(value)
        except (TypeError, ValueError):
            return value
    return value


# ── Excel writer ───────────────────────────────────────────────────────────


def to_excel(
    datapoints: list[DataPoint],
    path: str | Path,
    *,
    summary_text: str | None = None,
    insights: str | None = None,
    audit_summary: str | None = None,
    flags: dict | None = None,
) -> Path:
    """Write a polished multi-sheet workbook for analyst hand-off."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.dimensions import ColumnDimension

    path = Path(path)
    flags = flags or {}
    s = _styles()

    companies = sorted({dp.company for dp in datapoints})
    metric_keys_seen: list[str] = []
    for dp in datapoints:
        if dp.metric not in metric_keys_seen:
            metric_keys_seen.append(dp.metric)
    # Prefer the canonical METRICS order, then any custom metrics
    ordered_metrics = [m for m in METRICS if m in metric_keys_seen]
    custom = [m for m in metric_keys_seen if m not in METRICS]
    ordered_metrics.extend(sorted(custom))

    ok_dps = [dp for dp in datapoints if dp.ok]
    fail_dps = [dp for dp in datapoints if not dp.ok]

    wb = Workbook()
    # Remove the default sheet — we'll create our own
    wb.remove(wb.active)

    # ── Sheet 1: Cover ─────────────────────────────────────────────────────
    cover = wb.create_sheet("Cover")
    _write_cover_sheet(cover, datapoints, ok_dps, fail_dps, companies,
                       ordered_metrics, audit_summary, insights, s)

    # ── Sheet 2: Summary ───────────────────────────────────────────────────
    summary = wb.create_sheet("Summary")
    _write_summary_sheet(summary, datapoints, ok_dps, fail_dps, companies,
                         ordered_metrics, flags, audit_summary, insights, s)

    # ── Sheet 3: Where Con Edison Stands ───────────────────────────────────
    standing_sheet = wb.create_sheet("Where Con Ed Stands")
    _write_standing_sheet(standing_sheet, datapoints, ordered_metrics, s)

    # ── Sheet 4: Benchmark (wide, formatted) ───────────────────────────────
    bench = wb.create_sheet("Benchmark")
    _write_benchmark_sheet(bench, datapoints, companies, ordered_metrics, flags, s)

    # ── Sheet 5: Per metric (one labeled block per metric) ─────────────────
    per_metric = wb.create_sheet("Per metric")
    _write_per_metric_sheet(per_metric, datapoints, companies, ordered_metrics, flags, s)

    # ── Sheet 6: Evidence ledger ───────────────────────────────────────────
    evidence = wb.create_sheet("Evidence")
    _write_evidence_sheet(evidence, datapoints, flags, s)

    # ── Sheet 7: Official company website evidence ────────────────────────
    website_rows = collect_company_website_evidence(datapoints, flags=flags)
    if website_rows:
        website = wb.create_sheet("Company Website Evidence")
        _write_company_website_sheet(website, website_rows, s)

    # ── Sheet 8: Normalized metrics ────────────────────────────────────────
    normalized_rows = calculate_normalized_benchmarks(datapoints)
    if normalized_rows:
        norm = wb.create_sheet("Normalized metrics")
        _write_normalized_sheet(norm, normalized_rows, s)

    # ── Sheet 9: Data dictionary ───────────────────────────────────────────
    dictionary = wb.create_sheet("Data Dictionary")
    _write_data_dictionary_sheet(dictionary, ordered_metrics, s)

    # ── Sheet 10: Benchmark unit glossary ─────────────────────────────────
    glossary = wb.create_sheet("Benchmark Unit Glossary")
    _write_unit_glossary_sheet(glossary, ordered_metrics, s)

    # ── Sheet 11: Source priority ──────────────────────────────────────────
    priority = wb.create_sheet("Source Priority")
    _write_source_priority_sheet(priority, s)

    # ── Sheet 12: Failures & gaps ──────────────────────────────────────────
    if fail_dps:
        fails = wb.create_sheet("Failures & gaps")
        _write_failures_sheet(fails, fail_dps, flags, s)

    # ── Sheet 13: AI Audit ─────────────────────────────────────────────────
    if audit_summary or insights:
        audit = wb.create_sheet("AI Audit")
        _write_audit_sheet(audit, audit_summary, insights, s)

    # ── Sheet 14: Attempts log (hidden) ────────────────────────────────────
    attempt_rows = []
    for dp in datapoints:
        for a in dp.attempts:
            attempt_rows.append({
                "Company": dp.company,
                "Metric": dp.metric,
                "Source": a.source,
                "URL": a.url,
                "Method": a.method,
                "Status": a.status_code,
                "OK": a.success,
                "Time (ms)": a.duration_ms,
                "Error": a.error,
                "Preview": (a.response_preview or "")[:240],
            })
    if attempt_rows:
        att = wb.create_sheet("Attempts log")
        _write_attempts_sheet(att, attempt_rows, s)
        att.sheet_state = "hidden"

    wb.save(path)
    return path


# ── Sheet writers ──────────────────────────────────────────────────────────


def _write_summary_sheet(ws, datapoints, ok_dps, fail_dps, companies,
                         ordered_metrics, flags, audit_summary, insights, s):
    """Brief executive summary with metric-specific ranking direction."""
    from openpyxl.styles import Alignment
    from openpyxl.utils import get_column_letter
    from pipeline.ai_layer import compute_standing

    standings = compute_standing(datapoints, focus_company="Con Edison")
    total = len(datapoints)
    ok_n = len(ok_dps)
    fail_n = len(fail_dps)
    confidences = [float(dp.confidence_score or 0.0) for dp in ok_dps if dp.confidence_score is not None]
    avg_conf = sum(confidences) / max(1, len(confidences))

    verdict_counts = defaultdict(int)
    for metric in ordered_metrics:
        verdict_counts[standings.get(metric, {}).get("verdict", "No data")] += 1

    ws["A1"] = "Executive Summary"
    ws["A1"].font = s["title_font"]
    ws.row_dimensions[1].height = 28
    ws["A2"] = (
        "Brief readout for the benchmark run. Rankings are contextual: lower values win "
        "for reliability/risk/environment metrics, while higher values win for giving, "
        "investment, satisfaction, and other benefit metrics."
    )
    ws["A2"].font = s["subtitle_font"]
    ws.merge_cells("A2:F2")

    row = 4
    ws.cell(row=row, column=1, value="Run coverage").font = s["section_font"]
    row += 1
    kpis = [
        ("Companies", len(companies)),
        ("Metrics", len(ordered_metrics)),
        ("Successful values", f"{ok_n} of {total} ({ok_n / max(1, total) * 100:.0f}%)"),
        ("Missing values", fail_n),
        ("Average confidence", f"{avg_conf:.2f}" if confidences else "--"),
    ]
    for label, value in kpis:
        ws.cell(row=row, column=1, value=label).font = s["label_font"]
        ws.cell(row=row, column=2, value=_sanitize_for_excel(value)).font = s["body_font"]
        row += 1

    row += 1
    ws.cell(row=row, column=1, value="Con Edison standing").font = s["section_font"]
    row += 1
    standing_lines = [
        ("Top performer", verdict_counts.get("Top performer", 0)),
        ("Above median", verdict_counts.get("Above median", 0)),
        ("Median", verdict_counts.get("Median", 0)),
        ("Below median", verdict_counts.get("Below median", 0)),
        ("Lowest", verdict_counts.get("Lowest", 0)),
        ("No data", verdict_counts.get("No data", 0)),
    ]
    for label, value in standing_lines:
        ws.cell(row=row, column=1, value=label).font = s["label_font"]
        ws.cell(row=row, column=2, value=value).font = s["body_font"]
        row += 1

    row += 1
    ws.cell(row=row, column=1, value="Quality double-check").font = s["section_font"]
    row += 1
    flag_counts: dict[str, int] = defaultdict(int)
    for info in (flags or {}).values():
        flag_counts[info.get("flag", "")] += 1
    quality_lines = [
        ("✅ Looks good", flag_counts.get("✅", 0)),
        ("⚠️ Caveat / review", flag_counts.get("⚠️", 0)),
        ("🚩 Investigate", flag_counts.get("🚩", 0)),
        ("ℹ️ Not applicable", flag_counts.get("ℹ️", 0)),
    ]
    for label, value in quality_lines:
        ws.cell(row=row, column=1, value=label).font = s["label_font"]
        ws.cell(row=row, column=2, value=value).font = s["body_font"]
        row += 1

    row += 2
    headers = ["Metric", "Direction", "Verdict", "Rank", "Con Ed value", "Peer median", "Readout"]
    for col_idx, h in enumerate(headers, 1):
        c = ws.cell(row=row, column=col_idx, value=h)
        c.fill = s["header_fill"]
        c.font = s["header_font"]
        c.alignment = s["header_align"]
        c.border = s["border"]
    row += 1

    for r_offset, metric in enumerate(ordered_metrics):
        ctx = metric_context(metric)
        info = standings.get(metric, {})
        values = [
            ctx.get("label", metric),
            info.get("direction") or ctx.get("direction", "higher is better"),
            info.get("verdict", "No data"),
            f"#{info.get('rank')} of {info.get('of_total')}" if info.get("rank") else "--",
            info.get("focus_value"),
            info.get("peer_median"),
            info.get("vs_median_text") or info.get("narrative", ""),
        ]
        verdict = info.get("verdict")
        fill = {
            "Top performer": s["good_fill"],
            "Above median": s["good_fill"],
            "Median": s["warn_fill"],
            "Below median": s["warn_fill"],
            "Lowest": s["bad_fill"],
            "No data": s["info_fill"],
        }.get(verdict)
        for col_idx, value in enumerate(values, 1):
            c = ws.cell(row=row, column=col_idx, value=_sanitize_for_excel(value))
            c.border = s["border"]
            c.alignment = s["body_align"]
            c.font = s["body_font"]
            if fill is not None:
                c.fill = fill
            if col_idx in (5, 6):
                c.number_format = _number_format_for(str(ctx.get("unit", "")))
        row += 1

    row += 2
    ws.cell(row=row, column=1, value="Source mix").font = s["section_font"]
    row += 1
    source_count: dict[str, int] = defaultdict(int)
    for dp in ok_dps:
        source_count[(dp.source_name or "unknown").split(" -- ")[0].split(" — ")[0]] += 1
    if source_count:
        for source, n in sorted(source_count.items(), key=lambda x: -x[1]):
            ws.cell(row=row, column=1, value=_sanitize_for_excel(source)).font = s["body_font"]
            ws.cell(row=row, column=2, value=n).font = s["body_font"]
            row += 1
    else:
        ws.cell(row=row, column=1, value="No successful source values.").font = s["body_font"]
        row += 1

    if audit_summary or insights:
        row += 2
        ws.cell(row=row, column=1, value="AI / audit excerpt").font = s["section_font"]
        row += 1
        excerpt_source = audit_summary or insights or ""
        excerpt = "\n".join(str(excerpt_source).splitlines()[:8])
        c = ws.cell(row=row, column=1, value=_sanitize_for_excel(excerpt))
        c.alignment = Alignment(vertical="top", wrap_text=True)
        c.font = s["body_font"]
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=7)
        ws.row_dimensions[row].height = 90

    widths = [30, 22, 16, 14, 16, 16, 70]
    for idx, width in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(idx)].width = width
    ws.freeze_panes = "A14"
    ws.sheet_view.showGridLines = False


def _write_cover_sheet(ws, datapoints, ok_dps, fail_dps, companies,
                       ordered_metrics, audit_summary, insights, s):
    """One-page executive brief."""
    from openpyxl.utils import get_column_letter

    confidences = [dp.confidence_score for dp in ok_dps if dp.confidence_score]
    avg_conf = sum(confidences) / max(1, len(confidences))

    # Title
    ws["A1"] = "Utility Benchmark — Run Summary"
    ws["A1"].font = s["title_font"]
    ws.row_dimensions[1].height = 30

    ws["A2"] = f"Compiled {datetime.utcnow().strftime('%B %d, %Y · %H:%M UTC')}"
    ws["A2"].font = s["subtitle_font"]

    ws.row_dimensions[3].height = 10  # spacer

    row = 4
    def _section(text):
        nonlocal row
        ws.cell(row=row, column=1, value=text).font = s["section_font"]
        row += 1

    def _kv(label, value):
        nonlocal row
        c1 = ws.cell(row=row, column=1, value=_sanitize_for_excel(label))
        c1.font = s["label_font"]
        c1.alignment = s["body_align"]
        c2 = ws.cell(row=row, column=2, value=_sanitize_for_excel(str(value)))
        c2.font = s["body_font"]
        c2.alignment = s["body_align"]
        row += 1

    _section("Scope")
    _kv("Companies", f"{len(companies)} — {', '.join(companies)}")
    _kv("Metrics", f"{len(ordered_metrics)} — " +
        ", ".join(str(metric_context(m).get("label", m)) for m in ordered_metrics))
    row += 1

    _section("Coverage")
    _kv("Total (company × metric) pairs", len(datapoints))
    _kv("Successful extractions", f"{len(ok_dps)} ({len(ok_dps)/max(1,len(datapoints))*100:.0f}%)")
    _kv("Null (with reason)", len(fail_dps))
    _kv("Average confidence (when value present)", f"{avg_conf:.2f}")
    row += 1

    _section("Confidence breakdown")
    for threshold, label in [(0.90, "Government API exact (≥ 0.90)"),
                              (0.75, "ProPublica 990 / derived (≥ 0.75)"),
                              (0.60, "CSR PDF (≥ 0.60)"),
                              (0.50, "Third-party survey (≥ 0.50)")]:
        n = sum(1 for c in confidences if c >= threshold)
        _kv(label, n)
    row += 1

    _section("Source mix (successful values only)")
    source_count: dict[str, int] = defaultdict(int)
    for dp in ok_dps:
        key = (dp.source_name or "unknown").split(" — ")[0]
        source_count[key] += 1
    for src, n in sorted(source_count.items(), key=lambda x: -x[1]):
        _kv(src, n)
    row += 1

    if audit_summary:
        _section("Data quality audit (excerpt)")
        # Show first ~6 lines
        excerpt = "\n".join((audit_summary or "").split("\n")[:8])
        c = ws.cell(row=row, column=1, value=_sanitize_for_excel(excerpt))
        c.alignment = s["body_align"]
        c.font = s["body_font"]
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=2)
        ws.row_dimensions[row].height = 100
        row += 1
        ws.cell(row=row, column=1, value="(Full audit on the 'AI Audit' sheet.)").font = s["subtitle_font"]
        row += 2

    # Column widths
    ws.column_dimensions["A"].width = 38
    ws.column_dimensions["B"].width = 80

    # Hide gridlines for a cleaner look
    ws.sheet_view.showGridLines = False


def _write_standing_sheet(ws, datapoints, ordered_metrics, s):
    """Sheet showing Con Edison's standing on each metric.

    Rank #1 is always best, but "best" is contextual.  Lower wins for outage
    frequency, outage duration, emissions, complaints, cost/risk metrics; higher
    wins for giving, investment, satisfaction, renewables, and similar metrics.
    """
    from openpyxl.styles import Alignment
    from pipeline.ai_layer import compute_standing

    standings = compute_standing(datapoints, focus_company="Con Edison")

    ws["A1"] = "Where Con Edison Stands"
    ws["A1"].font = s["title_font"]
    ws.row_dimensions[1].height = 28
    ws["A2"] = (
        "For every metric, this sheet shows Con Edison's rank, distance from the peer "
        "median, and leader/laggard. Rank direction is metric-specific: lower is better "
        "for outage/reliability/emissions/risk metrics; higher is better for giving, "
        "investment, satisfaction, and other benefit metrics."
    )
    ws["A2"].font = s["subtitle_font"]
    ws.row_dimensions[2].height = 34
    ws.merge_cells("A2:L2")

    headers = [
        "Metric", "Direction", "Verdict", "Con Ed value", "Rank", "of",
        "Peer median", "Directional vs median", "Leader (Company / value)",
        "Laggard (Company / value)", "Ranking rationale", "Narrative",
    ]
    for col_idx, h in enumerate(headers, 1):
        cell = ws.cell(row=4, column=col_idx, value=h)
        cell.fill = s["header_fill"]
        cell.font = s["header_font"]
        cell.alignment = s["header_align"]
        cell.border = s["border"]
    ws.row_dimensions[4].height = 32

    row = 5
    for metric_key in ordered_metrics:
        info = standings.get(metric_key, {})
        ctx = metric_context(metric_key)
        label = ctx.get("label", metric_key)
        unit = str(ctx.get("unit", ""))
        verdict = info.get("verdict", "—")
        direction = info.get("direction") or ctx.get("direction", "higher is better")
        direction_reason = info.get("direction_reason") or ctx.get("direction_reason", "")

        verdict_fill = {
            "Top performer": s["good_fill"],
            "Above median":  s["good_fill"],
            "Median":        s["warn_fill"],
            "Below median":  s["warn_fill"],
            "Lowest":        s["bad_fill"],
            "No data":       s["info_fill"],
            "Only data point": s["info_fill"],
        }.get(verdict)

        row_values = [
            label,
            direction,
            verdict,
            info.get("focus_value") if info.get("focus_value") is not None else "—",
            info.get("rank") or "—",
            info.get("of_total") or "—",
            info.get("peer_median") if info.get("peer_median") is not None else "—",
            info.get("vs_median_text") or "—",
            f"{info['best'][0]}: {info['best'][1]:g}" if info.get("best") else "—",
            f"{info['worst'][0]}: {info['worst'][1]:g}" if info.get("worst") else "—",
            direction_reason,
            info.get("narrative", ""),
        ]
        for col_idx, value in enumerate(row_values, 1):
            c = ws.cell(row=row, column=col_idx, value=_sanitize_for_excel(value))
            c.border = s["border"]
            c.font = s["label_font"] if col_idx == 1 else s["body_font"]
            c.alignment = Alignment(horizontal="right" if col_idx in (4, 7) else "left",
                                    vertical="top", wrap_text=True)
            if col_idx in (4, 7) and isinstance(value, (int, float)):
                c.number_format = _number_format_for(unit)
            if verdict_fill is not None:
                c.fill = verdict_fill
        row += 1

    widths = [28, 20, 16, 14, 8, 6, 14, 24, 30, 30, 44, 70]
    for idx, width in enumerate(widths, 1):
        from openpyxl.utils import get_column_letter
        ws.column_dimensions[get_column_letter(idx)].width = width
    ws.freeze_panes = "A5"
    ws.sheet_view.showGridLines = False


def _write_benchmark_sheet(ws, datapoints, companies, ordered_metrics, flags, s):
    """Wide companies × metrics table, cleanly formatted."""
    from openpyxl.utils import get_column_letter
    from openpyxl.styles import Alignment

    # Title
    ws["A1"] = "Benchmark — Companies × Metrics"
    ws["A1"].font = s["title_font"]
    ws.row_dimensions[1].height = 28
    ws.merge_cells(start_row=1, start_column=1,
                   end_row=1, end_column=1 + len(ordered_metrics) + 1)

    ws["A2"] = (
        "Each cell shows the value with a flag emoji.  ✅ verified · "
        "⚠️ caveat · 🚩 data exists but couldn't be retrieved · "
        "ℹ️ not applicable · — null"
    )
    ws["A2"].font = s["subtitle_font"]
    ws.row_dimensions[2].height = 20
    ws.merge_cells(start_row=2, start_column=1,
                   end_row=2, end_column=1 + len(ordered_metrics) + 1)

    # Header row at row 4
    header_row = 4
    headers = ["Company"] + [
        f"{METRICS.get(m, {}).get('label', m)}\n({METRICS.get(m, {}).get('unit', '')})"
        for m in ordered_metrics
    ] + ["Flags summary"]
    for col_idx, h in enumerate(headers, 1):
        cell = ws.cell(row=header_row, column=col_idx, value=_sanitize_for_excel(h))
        cell.fill = s["header_fill"]
        cell.font = s["header_font"]
        cell.alignment = s["header_align"]
        cell.border = s["border"]
    ws.row_dimensions[header_row].height = 36

    # Body rows
    for r_offset, company in enumerate(companies):
        excel_row = header_row + 1 + r_offset
        # Company name cell
        c = ws.cell(row=excel_row, column=1, value=_sanitize_for_excel(company))
        c.font = s["label_font"]
        c.alignment = s["body_align"]
        c.border = s["border"]

        flag_summary: dict[str, int] = defaultdict(int)
        for col_idx, metric in enumerate(ordered_metrics, 2):
            dp = next((d for d in datapoints if d.company == company and d.metric == metric), None)
            flag_info = flags.get((company, metric), {})
            flag = flag_info.get("flag", "")
            cell = ws.cell(row=excel_row, column=col_idx)
            unit = str(metric_context(metric).get("unit", ""))

            if dp and dp.ok:
                # Real number: store as number, format via number_format
                cell.value = _value_for_excel(dp.value, unit)
                cell.number_format = _number_format_for(unit)
                cell.alignment = Alignment(horizontal="right", vertical="center")
                # Set flag in a comment so the cell stays a number
                from openpyxl.comments import Comment
                if flag:
                    flag_text = (flag_info.get("reason") or "")[:200]
                    cell.comment = Comment(f"{flag}  {flag_text}", "Pipeline")
            else:
                # Null cell: show flag + em-dash
                cell.value = f"{flag} —"
                cell.alignment = Alignment(horizontal="center", vertical="center")
                cell.font = s["body_font"]

            cell.border = s["border"]
            if flag:
                flag_summary[flag] += 1
            # Zebra striping
            if r_offset % 2 == 1 and not (dp and dp.ok):
                cell.fill = s["zebra_fill"]
            elif r_offset % 2 == 1:
                cell.fill = s["zebra_fill"]

        # Flags summary column
        summary_str = "  ".join(f"{flag}{n}" for flag, n in sorted(flag_summary.items()))
        last_cell = ws.cell(row=excel_row, column=len(headers), value=summary_str)
        last_cell.alignment = Alignment(horizontal="left", vertical="center")
        last_cell.border = s["border"]
        last_cell.font = s["body_font"]
        if r_offset % 2 == 1:
            last_cell.fill = s["zebra_fill"]

    # Column widths
    ws.column_dimensions["A"].width = 28
    for col_idx in range(2, len(ordered_metrics) + 2):
        ws.column_dimensions[get_column_letter(col_idx)].width = 18
    ws.column_dimensions[get_column_letter(len(headers))].width = 20

    # Freeze panes at top-left of data
    ws.freeze_panes = ws.cell(row=header_row + 1, column=2).coordinate

    # Autofilter
    last_col = get_column_letter(len(headers))
    last_row = header_row + len(companies)
    ws.auto_filter.ref = f"A{header_row}:{last_col}{last_row}"

    ws.sheet_view.showGridLines = False


def _write_per_metric_sheet(ws, datapoints, companies, ordered_metrics, flags, s):
    """One labeled block per metric, with each company's value clearly tied to it."""
    from openpyxl.utils import get_column_letter
    from openpyxl.styles import Alignment

    ws["A1"] = "Per metric — companies and values"
    ws["A1"].font = s["title_font"]
    ws.row_dimensions[1].height = 28

    ws["A2"] = ("One block per metric. Each company is on its own row inside "
                "the block, so you can see exactly which value belongs to which company.")
    ws["A2"].font = s["subtitle_font"]
    ws.row_dimensions[2].height = 18

    row = 4
    for metric in ordered_metrics:
        meta = metric_context(metric)
        label = meta.get("label", metric)
        unit = str(meta.get("unit", ""))
        description = meta.get("description", "(custom metric)")
        expected = meta.get("expected_range", "n/a")
        lower_better = bool(meta.get("lower_is_better", False))
        direction = meta.get("direction", "lower is better" if lower_better else "higher is better")
        direction_reason = meta.get("direction_reason", "")

        # Section header
        section_title = f"{label}" + (f"  ·  {unit}" if unit else "")
        cell = ws.cell(row=row, column=1, value=section_title)
        cell.font = s["section_font"]
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=6)
        ws.row_dimensions[row].height = 22
        row += 1

        # Description line
        c = ws.cell(row=row, column=1,
                    value=f"{description} · expected {expected} · {direction} · {direction_reason}")
        c.font = s["subtitle_font"]
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=8)
        row += 1

        # Column headers for this block
        headers = ["Flag", "Company", "Value", "Unit", "Year",
                   "Confidence", "Source", "Source URL"]
        for col_idx, h in enumerate(headers, 1):
            hc = ws.cell(row=row, column=col_idx, value=h)
            hc.fill = s["header_fill"]
            hc.font = s["header_font"]
            hc.alignment = s["header_align"]
            hc.border = s["border"]
        ws.row_dimensions[row].height = 22
        row += 1

        # Sort companies by value (high→low or low→high based on lower_is_better),
        # nulls at bottom
        rows_data = []
        for company in companies:
            dp = next((d for d in datapoints if d.company == company and d.metric == metric), None)
            flag_info = flags.get((company, metric), {})
            rows_data.append((company, dp, flag_info))

        def sort_key(t):
            _, dp, _ = t
            if dp and dp.ok:
                return (0, -dp.value if not lower_better else dp.value)
            return (1, 0)
        rows_data.sort(key=sort_key)

        for r_offset, (company, dp, flag_info) in enumerate(rows_data):
            flag = flag_info.get("flag", "")
            zebra = (r_offset % 2 == 1)

            cells = []
            # Flag
            c = ws.cell(row=row, column=1, value=flag)
            c.alignment = Alignment(horizontal="center", vertical="center")
            cells.append(c)
            # Company
            c = ws.cell(row=row, column=2, value=_sanitize_for_excel(company))
            c.font = s["label_font"]
            cells.append(c)
            # Value
            if dp and dp.ok:
                vc = ws.cell(row=row, column=3, value=_value_for_excel(dp.value, unit))
                vc.number_format = _number_format_for(unit)
                vc.alignment = Alignment(horizontal="right", vertical="center")
            else:
                # Show "—" with flag-colored fill so failures are scannable
                vc = ws.cell(row=row, column=3, value="—")
                vc.alignment = Alignment(horizontal="right", vertical="center")
                if flag == "🚩":
                    vc.fill = s["bad_fill"]
                elif flag == "ℹ️":
                    vc.fill = s["info_fill"]
            cells.append(vc)
            # Unit
            c = ws.cell(row=row, column=4, value=unit)
            c.alignment = Alignment(horizontal="left", vertical="center")
            cells.append(c)
            # Year
            c = ws.cell(row=row, column=5, value=_sanitize_for_excel(dp.year if dp and dp.ok else "—"))
            cells.append(c)
            # Confidence (always present — 0.00 for missing)
            conf_val = dp.confidence_score if dp else 0.0
            cc = ws.cell(row=row, column=6, value=conf_val if conf_val is not None else 0.0)
            cc.number_format = "0.00"
            cc.alignment = Alignment(horizontal="right", vertical="center")
            cells.append(cc)
            # Source name (or reason for failure)
            if dp and dp.ok:
                source_text = (dp.source_name or "").split(" — ")[0]
            else:
                source_text = (flag_info.get("reason") or "(see Failures sheet)")[:200]
            c = ws.cell(row=row, column=7, value=_sanitize_for_excel(source_text))
            c.alignment = s["body_align"]
            cells.append(c)
            # Source URL (clickable)
            if dp and dp.ok and dp.source_url:
                url_cell = ws.cell(row=row, column=8, value=dp.source_url)
                url_cell.hyperlink = dp.source_url
                url_cell.style = "Hyperlink"
                url_cell.alignment = s["body_align"]
            else:
                url_cell = ws.cell(row=row, column=8, value="—")
                url_cell.alignment = Alignment(horizontal="center")
            cells.append(url_cell)

            # Apply zebra striping + borders + body font
            for cc in cells:
                cc.border = s["border"]
                if cc.font is None or cc.font.bold is False:
                    cc.font = s["body_font"]
                if zebra and cc.fill.start_color.rgb in (None, "00000000"):
                    cc.fill = s["zebra_fill"]
            row += 1

        row += 1  # spacer between metrics

    # Column widths
    ws.column_dimensions["A"].width = 8     # Flag
    ws.column_dimensions["B"].width = 28    # Company
    ws.column_dimensions["C"].width = 14    # Value
    ws.column_dimensions["D"].width = 12    # Unit
    ws.column_dimensions["E"].width = 12    # Year
    ws.column_dimensions["F"].width = 12    # Confidence
    ws.column_dimensions["G"].width = 32    # Source
    ws.column_dimensions["H"].width = 50    # URL

    ws.sheet_view.showGridLines = False


def _write_failures_sheet(ws, fail_dps, flags, s):
    """Dedicated failures sheet with 'what this means' plain-English column."""
    from openpyxl.utils import get_column_letter
    from openpyxl.styles import Alignment

    ws["A1"] = "Failures & gaps"
    ws["A1"].font = s["title_font"]
    ws.row_dimensions[1].height = 28

    ws["A2"] = ("These are honest reports of what couldn't be retrieved.  "
                "Some are legitimate (ℹ️) — the data doesn't exist for that combination.  "
                "Others (🚩) are likely retrievable manually — see 'What this means' for guidance.")
    ws["A2"].font = s["subtitle_font"]
    ws.row_dimensions[2].height = 32
    ws.merge_cells("A2:F2")

    headers = ["Flag", "Company", "Metric", "What this means (plain English)",
               "Technical reason", "Sources tried"]
    for col_idx, h in enumerate(headers, 1):
        cell = ws.cell(row=4, column=col_idx, value=h)
        cell.fill = s["header_fill"]
        cell.font = s["header_font"]
        cell.alignment = s["header_align"]
        cell.border = s["border"]
    ws.row_dimensions[4].height = 28

    for r_offset, dp in enumerate(fail_dps):
        excel_row = 5 + r_offset
        flag_info = flags.get((dp.company, dp.metric), {})
        flag = flag_info.get("flag", "🚩")
        meta = METRICS.get(dp.metric, {})

        cells = [
            ws.cell(row=excel_row, column=1, value=flag),
            ws.cell(row=excel_row, column=2, value=_sanitize_for_excel(dp.company)),
            ws.cell(row=excel_row, column=3, value=_sanitize_for_excel(meta.get("label", dp.metric))),
            ws.cell(row=excel_row, column=4, value=_sanitize_for_excel(flag_info.get("reason", "")[:500])),
            ws.cell(row=excel_row, column=5, value=_sanitize_for_excel((dp.error or {}).get("reason", "")[:500])),
            ws.cell(row=excel_row, column=6, value=_sanitize_for_excel(", ".join((dp.error or {}).get("attempted_sources", []))[:200])),
        ]
        for c in cells:
            c.border = s["border"]
            c.alignment = s["body_align"]
            c.font = s["body_font"]
        # Color-code the row by flag
        if flag == "ℹ️":
            for c in cells:
                c.fill = s["info_fill"]
        elif flag == "🚩":
            for c in cells:
                c.fill = s["bad_fill"]

    # Column widths
    ws.column_dimensions["A"].width = 6
    ws.column_dimensions["B"].width = 24
    ws.column_dimensions["C"].width = 28
    ws.column_dimensions["D"].width = 60
    ws.column_dimensions["E"].width = 50
    ws.column_dimensions["F"].width = 35

    ws.freeze_panes = "A5"
    ws.sheet_view.showGridLines = False


def _write_audit_sheet(ws, audit_summary, insights, s):
    """AI audit + insights, formatted for reading."""
    from openpyxl.utils import get_column_letter
    from openpyxl.styles import Alignment

    ws["A1"] = "AI Audit & Insights"
    ws["A1"].font = s["title_font"]
    ws.row_dimensions[1].height = 28

    ws["A2"] = ("Generated after the data was compiled by the selected AI provider(s).  "
                "Audit reviews every value for plausibility, unit/scope issues, and source caveats; "
                "insights highlight strategic findings.")
    ws["A2"].font = s["subtitle_font"]
    ws.row_dimensions[2].height = 18

    row = 4
    if audit_summary:
        ws.cell(row=row, column=1, value="Data quality audit").font = s["section_font"]
        row += 1
        for line in (audit_summary or "").split("\n"):
            line = line.strip()
            if not line:
                row += 1
                continue
            c = ws.cell(row=row, column=1, value=_sanitize_for_excel(line))
            c.alignment = s["body_align"]
            c.font = s["body_font"]
            ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=4)
            row += 1
        row += 2

    if insights:
        ws.cell(row=row, column=1, value="Strategic insights").font = s["section_font"]
        row += 1
        for line in (insights or "").split("\n"):
            line = line.strip()
            if not line:
                row += 1
                continue
            c = ws.cell(row=row, column=1, value=_sanitize_for_excel(line))
            c.alignment = s["body_align"]
            c.font = s["body_font"]
            ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=4)
            row += 1

    ws.column_dimensions["A"].width = 90
    ws.sheet_view.showGridLines = False


def _write_evidence_sheet(ws, datapoints, flags, s):
    """Audit-grade evidence ledger for every datapoint."""
    from openpyxl.styles import Alignment
    from openpyxl.utils import get_column_letter

    ws["A1"] = "Evidence ledger"
    ws["A1"].font = s["title_font"]
    ws.row_dimensions[1].height = 28
    ws["A2"] = (
        "Every value and null result with source category, verification status, "
        "page/table/snippet when available, and extraction method."
    )
    ws["A2"].font = s["subtitle_font"]
    ws.merge_cells("A2:P2")

    headers = [
        "Company", "Metric", "Metric label", "Value", "Unit", "Year",
        "Status", "Source type", "Source name", "Source URL", "Page",
        "Table", "Snippet", "Extraction method", "Confidence", "Notes",
        "Error reason", "Flag", "Flag reason",
    ]
    for col_idx, h in enumerate(headers, 1):
        cell = ws.cell(row=4, column=col_idx, value=h)
        cell.fill = s["header_fill"]
        cell.font = s["header_font"]
        cell.alignment = s["header_align"]
        cell.border = s["border"]
    ws.row_dimensions[4].height = 28

    for r_offset, dp in enumerate(datapoints):
        row = 5 + r_offset
        meta = METRICS.get(dp.metric, {})
        flag_info = flags.get((dp.company, dp.metric), {}) if flags else {}
        values = [
            dp.company,
            dp.metric,
            meta.get("label", dp.metric),
            _value_for_excel(dp.value, dp.unit) if dp.ok else None,
            dp.unit,
            dp.year,
            dp.evidence_status(),
            dp.inferred_source_type(),
            dp.source_name,
            dp.source_url,
            dp.page,
            dp.table,
            dp.snippet,
            dp.extraction_method,
            dp.confidence_score,
            dp.notes,
            (dp.error or {}).get("reason") if dp.error else None,
            flag_info.get("flag"),
            flag_info.get("reason"),
        ]
        for col_idx, value in enumerate(values, 1):
            cell = ws.cell(row=row, column=col_idx, value=_sanitize_for_excel(value))
            cell.border = s["border"]
            cell.alignment = s["body_align"]
            cell.font = s["body_font"]
            if col_idx == 4 and dp.ok:
                cell.number_format = _number_format_for(dp.unit)
                cell.alignment = Alignment(horizontal="right", vertical="center")
            if col_idx == 10 and dp.source_url:
                cell.hyperlink = dp.source_url
                cell.style = "Hyperlink"
            if col_idx == 15:
                cell.number_format = "0.00"
        status_cell = ws.cell(row=row, column=7)
        if status_cell.value == "Verified":
            status_cell.fill = s["good_fill"]
        elif status_cell.value in ("Review", "AI Candidate", "Candidate"):
            status_cell.fill = s["warn_fill"]
        elif status_cell.value == "Missing":
            status_cell.fill = s["bad_fill"]

    widths = {
        "A": 24, "B": 26, "C": 30, "D": 14, "E": 14, "F": 12,
        "G": 16, "H": 34, "I": 34, "J": 55, "K": 10, "L": 24,
        "M": 70, "N": 24, "O": 12, "P": 55, "Q": 55, "R": 8, "S": 55,
    }
    for col, width in widths.items():
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "A5"
    if len(datapoints) > 0:
        ws.auto_filter.ref = f"A4:{get_column_letter(len(headers))}{4 + len(datapoints)}"
    ws.sheet_view.showGridLines = False



def _write_company_website_sheet(ws, website_rows, s):
    """Official company website / CSR evidence ledger."""
    from openpyxl.styles import Alignment
    from openpyxl.utils import get_column_letter

    ws["A1"] = "Official Company Website Data"
    ws["A1"].font = s["title_font"]
    ws.row_dimensions[1].height = 28
    ws["A2"] = (
        "Company self-reported evidence from official websites, ESG/CSR reports, "
        "sustainability data centers, and AI-discovered official company pages. "
        "These rows are useful for community metrics, but are separated from "
        "regulatory/filing evidence."
    )
    ws["A2"].font = s["subtitle_font"]
    ws.merge_cells("A2:M2")

    headers = [
        "Company", "Metric", "Metric label", "Value", "Unit", "Year",
        "Page/report type", "Source URL", "Official domain", "Trust label",
        "Evidence status", "Snippet / page evidence", "Notes",
        "AI / flag feedback", "Role in benchmark",
    ]
    for col_idx, h in enumerate(headers, 1):
        cell = ws.cell(row=4, column=col_idx, value=h)
        cell.fill = s["header_fill"]
        cell.font = s["header_font"]
        cell.alignment = s["header_align"]
        cell.border = s["border"]

    for r_offset, rowdata in enumerate(website_rows):
        row = 5 + r_offset
        vals = [
            rowdata.get("company"),
            rowdata.get("metric"),
            rowdata.get("metric_label"),
            rowdata.get("value"),
            rowdata.get("unit"),
            rowdata.get("year"),
            rowdata.get("page_or_report_type"),
            rowdata.get("source_url"),
            rowdata.get("official_domain_match"),
            rowdata.get("trust_label"),
            rowdata.get("evidence_status"),
            rowdata.get("snippet"),
            rowdata.get("notes"),
            rowdata.get("ai_feedback_in_flag"),
            rowdata.get("corroboration_role"),
        ]
        for col_idx, value in enumerate(vals, 1):
            cell = ws.cell(row=row, column=col_idx, value=_sanitize_for_excel(value))
            cell.border = s["border"]
            cell.alignment = s["body_align"]
            cell.font = s["body_font"]
            if col_idx == 4 and rowdata.get("value") is not None:
                cell.number_format = _number_format_for(str(rowdata.get("unit", "")))
                cell.alignment = Alignment(horizontal="right", vertical="center")
            if col_idx == 8 and rowdata.get("source_url"):
                cell.hyperlink = rowdata.get("source_url")
                cell.style = "Hyperlink"
            if r_offset % 2 == 1:
                cell.fill = s["zebra_fill"]
        trust_cell = ws.cell(row=row, column=10)
        trust = str(trust_cell.value or "")
        if trust.startswith("✅"):
            trust_cell.fill = s["good_fill"]
        elif trust.startswith("🚩"):
            trust_cell.fill = s["bad_fill"]
        else:
            trust_cell.fill = s["warn_fill"]

    widths = [24, 26, 30, 14, 14, 12, 34, 55, 22, 32, 18, 70, 55, 70, 42]
    for idx, width in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(idx)].width = width
    ws.freeze_panes = "A5"
    if website_rows:
        ws.auto_filter.ref = f"A4:{get_column_letter(len(headers))}{4 + len(website_rows)}"
    ws.sheet_view.showGridLines = False


def _write_normalized_sheet(ws, rows, s):
    """Derived per-customer and percent-of-revenue benchmarks."""
    from openpyxl.utils import get_column_letter

    ws["A1"] = "Normalized metrics"
    ws["A1"].font = s["title_font"]
    ws.row_dimensions[1].height = 28
    ws["A2"] = (
        "Derived metrics such as dollars per customer and percent of revenue. "
        "These are not separately scraped; they are calculated from the raw Evidence sheet."
    )
    ws["A2"].font = s["subtitle_font"]
    ws.merge_cells("A2:N2")

    headers = [
        "Company", "Derived metric", "Label", "Value", "Unit", "Peer average",
        "Peer median", "vs Peer median %", "Numerator", "Numerator value",
        "Denominator", "Denominator value", "Formula", "Confidence min", "Notes",
    ]
    for col_idx, h in enumerate(headers, 1):
        cell = ws.cell(row=4, column=col_idx, value=h)
        cell.fill = s["header_fill"]
        cell.font = s["header_font"]
        cell.alignment = s["header_align"]
        cell.border = s["border"]

    for r_offset, rowdata in enumerate(rows):
        row = 5 + r_offset
        vals = [
            rowdata.get("company"),
            rowdata.get("metric"),
            rowdata.get("label"),
            rowdata.get("value"),
            rowdata.get("unit"),
            rowdata.get("peer_average"),
            rowdata.get("peer_median"),
            (rowdata.get("vs_peer_median_pct") / 100.0) if rowdata.get("vs_peer_median_pct") is not None else None,
            rowdata.get("numerator_label"),
            rowdata.get("numerator_value"),
            rowdata.get("denominator_label"),
            rowdata.get("denominator_value"),
            rowdata.get("formula"),
            rowdata.get("confidence_min"),
            rowdata.get("notes"),
        ]
        for col_idx, value in enumerate(vals, 1):
            cell = ws.cell(row=row, column=col_idx, value=_sanitize_for_excel(value))
            cell.border = s["border"]
            cell.alignment = s["body_align"]
            cell.font = s["body_font"]
            if col_idx in (4, 6, 7):
                cell.number_format = _number_format_for(rowdata.get("unit", ""))
            elif col_idx == 8:
                cell.number_format = "+0.0%;-0.0%"
            elif col_idx == 14:
                cell.number_format = "0.00"
            if r_offset % 2 == 1:
                cell.fill = s["zebra_fill"]

    widths = [24, 34, 42, 14, 16, 16, 16, 16, 30, 18, 30, 18, 54, 14, 54]
    for idx, width in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(idx)].width = width
    ws.freeze_panes = "A5"
    if rows:
        ws.auto_filter.ref = f"A4:{get_column_letter(len(headers))}{4 + len(rows)}"
    ws.sheet_view.showGridLines = False


def _write_data_dictionary_sheet(ws, ordered_metrics, s):
    """Metric definitions and expected ranges."""
    from openpyxl.utils import get_column_letter

    ws["A1"] = "Data Dictionary"
    ws["A1"].font = s["title_font"]
    ws["A2"] = "Definitions, units, ranges, and preferred source notes for the selected metrics."
    ws["A2"].font = s["subtitle_font"]
    ws.merge_cells("A2:J2")

    headers = [
        "Metric key", "Label", "Category", "Unit", "Definition",
        "Expected range", "Plausible min", "Plausible max", "Direction", "Preferred source notes",
    ]
    for col_idx, h in enumerate(headers, 1):
        cell = ws.cell(row=4, column=col_idx, value=h)
        cell.fill = s["header_fill"]
        cell.font = s["header_font"]
        cell.alignment = s["header_align"]
        cell.border = s["border"]

    def source_note(metric: str) -> str:
        if metric in {"revenue"}:
            return "SEC EDGAR XBRL company facts preferred; AI/report fallback only as candidate."
        if metric in {"saidi", "saifi", "caidi", "customers_served"}:
            return "EIA Form 861 reliability workbook preferred; state PUC filings can corroborate."
        if metric in {"carbon_emissions", "renewable_pct"}:
            return "EPA eGRID for owned generation; company ESG/CSR reports or official company ESG data pages for total Scope 1 fleet/fugitive/company operations."
        if metric in {"transmission_line_miles", "rate_base", "operating_expenses_ferc"}:
            return "FERC Form 1/eForms XBRL preferred for operating-company values."
        if metric in {"foundation_grants_paid", "charitable_giving", "foundation_assets", "num_grants"}:
            return "IRS Form 990/990-PF via ProPublica preferred for foundation-specific metrics."
        if METRICS.get(metric, {}).get("category") == "philanthropy":
            return "Company CSR/sustainability report, official company program/foundation page, or state filing; AI result should remain a candidate until reviewed."
        return "No dedicated source policy yet; use Evidence sheet to review source quality."

    for r_offset, metric in enumerate(ordered_metrics):
        meta = METRICS.get(metric, {})
        ctx = metric_context(metric)
        values = [
            metric,
            ctx.get("label", metric),
            meta.get("category", "custom"),
            ctx.get("unit", ""),
            ctx.get("description", "Custom user-supplied metric."),
            ctx.get("expected_range", "n/a"),
            meta.get("plausible_min"),
            meta.get("plausible_max"),
            f"{ctx.get('direction', 'higher is better')} — {ctx.get('direction_reason', '')}",
            source_note(metric),
        ]
        row = 5 + r_offset
        for col_idx, value in enumerate(values, 1):
            cell = ws.cell(row=row, column=col_idx, value=_sanitize_for_excel(value))
            cell.border = s["border"]
            cell.alignment = s["body_align"]
            cell.font = s["body_font"]
            if r_offset % 2 == 1:
                cell.fill = s["zebra_fill"]

    # Append normalized metric formulas for transparency.
    row = 6 + len(ordered_metrics)
    ws.cell(row=row, column=1, value="Normalized metrics generated when inputs are available").font = s["section_font"]
    row += 1
    for spec in NORMALIZED_METRICS:
        ws.cell(row=row, column=1, value=spec["metric"])
        ws.cell(row=row, column=2, value=spec["label"])
        ws.cell(row=row, column=4, value=spec["unit"])
        ws.cell(row=row, column=5, value=spec["formula"])
        for col_idx in range(1, 6):
            ws.cell(row=row, column=col_idx).border = s["border"]
            ws.cell(row=row, column=col_idx).alignment = s["body_align"]
        row += 1

    widths = [28, 34, 18, 14, 70, 40, 14, 14, 18, 70]
    for idx, width in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(idx)].width = width
    ws.freeze_panes = "A5"
    ws.sheet_view.showGridLines = False



def _write_unit_glossary_sheet(ws, ordered_metrics, s):
    """Clean, analyst-friendly unit glossary.

    This intentionally avoids dumping raw Python/code-style definitions into
    Excel.  It explains how each unit is displayed, what values mean, and how
    ranks are interpreted.
    """
    from openpyxl.utils import get_column_letter

    ws["A1"] = "Benchmark Unit Glossary"
    ws["A1"].font = s["title_font"]
    ws["A2"] = (
        "Plain-English reference for the units and ranking direction used in this benchmark. "
        "Use this sheet when copying tables into a deck or briefing memo."
    )
    ws["A2"].font = s["subtitle_font"]
    ws.merge_cells("A2:G2")

    unit_explanations = {
        "$B": "Billions of U.S. dollars.",
        "$M": "Millions of U.S. dollars.",
        "%": "Percent. In Excel, stored as a fraction for display formatting.",
        "/100": "Score normalized to a 100-point scale where higher is generally better.",
        "M MT CO2e": "Million metric tons of carbon-dioxide equivalent greenhouse gas emissions.",
        "M MT CO2": "Million metric tons of carbon dioxide.",
        "min/yr": "Average customer outage minutes per year.",
        "min/interruption": "Average restoration minutes per interruption.",
        "interruptions/customer": "Average number of service interruptions per customer per year.",
        "customers": "Customer count.",
        "hrs/yr": "Employee volunteer hours per year.",
        "grants": "Number of grants.",
        "miles": "Miles of utility line or network infrastructure.",
        "MWh": "Megawatt-hours of electricity.",
        "GWh": "Gigawatt-hours of electricity.",
        "kWh": "Kilowatt-hours of electricity.",
    }

    headers = [
        "Metric", "Unit", "Unit explanation", "Ranking direction",
        "Why that direction", "Expected range", "Source priority reminder",
    ]
    for col_idx, h in enumerate(headers, 1):
        cell = ws.cell(row=4, column=col_idx, value=h)
        cell.fill = s["header_fill"]
        cell.font = s["header_font"]
        cell.alignment = s["header_align"]
        cell.border = s["border"]

    def source_hint(metric: str) -> str:
        if metric in {"revenue"}:
            return "SEC EDGAR/XBRL first; company annual report or AI candidate only if SEC is unavailable."
        if metric in {"saidi", "saifi", "caidi", "customers_served"}:
            return "EIA Form 861 first; state PSC reliability filings can corroborate."
        if metric == "carbon_emissions":
            return "EPA/eGRID for owned generation; ESG/CSR report for total Scope 1 fleet/fugitive/company operations."
        if metric in {"foundation_grants_paid", "charitable_giving", "foundation_assets", "num_grants"}:
            return "IRS 990/990-PF / ProPublica first; foundation/company pages can provide context."
        if metric in {"community_investment", "energy_assistance", "volunteer_hours", "employee_match", "stem_education_giving"}:
            return "Company ESG/CSR report or official company page; AI may corroborate but should remain transparent."
        return "Use Evidence and Company Website Evidence sheets to inspect source quality."

    for r_offset, metric in enumerate(ordered_metrics):
        ctx = metric_context(metric)
        unit = str(ctx.get("unit") or "")
        row = 5 + r_offset
        values = [
            ctx.get("label", metric),
            unit,
            unit_explanations.get(unit, "Custom/inferred unit. Check the Evidence sheet before comparing."),
            ctx.get("direction", "higher is better"),
            ctx.get("direction_reason", ""),
            ctx.get("expected_range", "n/a"),
            source_hint(metric),
        ]
        for col_idx, value in enumerate(values, 1):
            cell = ws.cell(row=row, column=col_idx, value=_sanitize_for_excel(value))
            cell.border = s["border"]
            cell.alignment = s["body_align"]
            cell.font = s["body_font"]
            if r_offset % 2 == 1:
                cell.fill = s["zebra_fill"]

    widths = [34, 16, 44, 22, 58, 44, 70]
    for idx, width in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(idx)].width = width
    ws.freeze_panes = "A5"
    ws.sheet_view.showGridLines = False


def _write_source_priority_sheet(ws, s):
    """Source hierarchy encoded in pipeline.source_policy."""
    from openpyxl.utils import get_column_letter

    ws["A1"] = "Source Priority"
    ws["A1"].font = s["title_font"]
    ws["A2"] = "Lower rank is preferred. AI is intentionally a second-chance/candidate layer, not the primary source of truth."
    ws["A2"].font = s["subtitle_font"]
    ws.merge_cells("A2:E2")

    headers = ["Rank", "Source type", "Examples", "Confidence band", "Use when"]
    for col_idx, h in enumerate(headers, 1):
        cell = ws.cell(row=4, column=col_idx, value=h)
        cell.fill = s["header_fill"]
        cell.font = s["header_font"]
        cell.alignment = s["header_align"]
        cell.border = s["border"]

    for r_offset, rowdata in enumerate(SOURCE_PRIORITY):
        row = 5 + r_offset
        vals = [rowdata.get("rank"), rowdata.get("source_type"), rowdata.get("examples"), rowdata.get("confidence_band"), rowdata.get("use_when")]
        for col_idx, value in enumerate(vals, 1):
            cell = ws.cell(row=row, column=col_idx, value=_sanitize_for_excel(value))
            cell.border = s["border"]
            cell.alignment = s["body_align"]
            cell.font = s["body_font"]
            if r_offset % 2 == 1:
                cell.fill = s["zebra_fill"]

    widths = [8, 38, 60, 18, 70]
    for idx, width in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(idx)].width = width
    ws.freeze_panes = "A5"
    ws.sheet_view.showGridLines = False


def _write_attempts_sheet(ws, attempt_rows, s):
    """Full HTTP attempt log for debugging.  Not pretty but complete."""
    from openpyxl.utils import get_column_letter

    df = pd.DataFrame(attempt_rows)
    df = _sanitize_dataframe(df)

    # Header
    for col_idx, h in enumerate(df.columns, 1):
        cell = ws.cell(row=1, column=col_idx, value=h)
        cell.fill = s["header_fill"]
        cell.font = s["header_font"]
        cell.alignment = s["header_align"]
        cell.border = s["border"]

    for r_offset, (_, rowdata) in enumerate(df.iterrows()):
        for col_idx, h in enumerate(df.columns, 1):
            ws.cell(row=2 + r_offset, column=col_idx,
                    value=_sanitize_for_excel(rowdata[h])).border = s["border"]

    widths = {"Company": 24, "Metric": 24, "Source": 28, "URL": 60, "Method": 12,
              "Status": 8, "OK": 6, "Time (ms)": 10, "Error": 40, "Preview": 50}
    for col_idx, h in enumerate(df.columns, 1):
        ws.column_dimensions[get_column_letter(col_idx)].width = widths.get(h, 18)

    ws.freeze_panes = "A2"
    if df.shape[0] > 0:
        last_col = get_column_letter(df.shape[1])
        ws.auto_filter.ref = f"A1:{last_col}{df.shape[0]+1}"
