"""
EIA Form 861 reliability connector.

Source: EIA Form 861, Annual Electric Power Industry Report
        https://www.eia.gov/electricity/data/eia861/

The Form 861 files are a government census of U.S. electric utilities. The
reliability workbook contains utility-level SAIDI, SAIFI, CAIDI, and customer
counts. This extractor downloads/caches the latest final annual ZIP file,
finds the reliability workbook, and matches rows by EIA utility ID first and
by EIA utility name second.

Supplies:
  - saidi              minutes/customer/year
  - saifi              interruptions/customer/year
  - caidi              minutes/interruption
  - customers_served   customer count, when present in the reliability sheet

The extractor is conservative: if a workbook shape changes or a company cannot
be matched, it returns a structured failure rather than inventing a value.
"""

from __future__ import annotations

import io
import logging
import os
import re
import time
import zipfile
from pathlib import Path
from typing import Iterable, Optional

from pipeline.models import DataPoint, ExtractionAttempt, METRICS, CONFIDENCE, make_failure
from pipeline.fetcher import fetch, FetchError
from pipeline.latest_sources import latest_eia861_year, eia861_candidate_urls, EIA861_PAGE
from pipeline.validate import validate_value, ValidationFailure
from .base import Extractor, register
from .company_registry import Company

log = logging.getLogger("eia_reliability")

# Latest annual EIA-861 final data lags calendar year-end. As of May 2026 the
# annual reliability release is FY2024; EIA-861M has 2025/2026 monthly sales and
# customer data but does not replace the annual reliability schedule.
EIA861_YEAR = latest_eia861_year()
EIA861_URLS = eia861_candidate_urls(EIA861_YEAR)
CACHE_DIR = Path(os.environ.get("EIA861_CACHE_DIR", ".cache/eia861"))
CACHE_FILE = CACHE_DIR / f"f861{EIA861_YEAR}.zip"
CACHE_TTL_SECONDS = int(os.environ.get("EIA861_CACHE_TTL_SECONDS", str(14 * 24 * 3600)))


class EiaReliabilityExtractor(Extractor):
    supplies_metrics = ("saidi", "saifi", "caidi", "customers_served")
    source_name = "EIA Form 861 Reliability"
    base_confidence = CONFIDENCE["gov_dataset_derived"]

    _cached_df = None

    def extract(self, company: Company, metrics: Iterable[str]) -> list[DataPoint]:
        wanted = [m for m in metrics if m in self.supplies_metrics]
        if not wanted:
            return []

        name_hints = self._company_name_hints(company)
        if not company.eia_op_ids and not name_hints:
            return [make_failure(
                company=company.name,
                metric=m,
                reason=("no EIA utility/operator ID or EIA utility name on file for this company. "
                        "Add eia_op_ids or eia_utility_names to the company registry or CUSTOM_COMPANY_JSON."),
                attempts=[],
            ) for m in wanted]

        attempts: list[ExtractionAttempt] = []
        try:
            df = self._load_reliability(attempts)
        except Exception as e:
            return [make_failure(
                company=company.name,
                metric=m,
                reason=f"could not load or parse EIA Form 861 reliability data: {e}",
                attempts=attempts,
            ) for m in wanted]

        id_col = self._find_utility_id_col(df)
        name_col = self._find_utility_name_col(df)
        if not id_col and not name_col:
            return [make_failure(
                company=company.name,
                metric=m,
                reason=("EIA reliability workbook missing both utility ID and utility name columns; "
                        f"got {list(df.columns)[:30]}"),
                attempts=attempts,
            ) for m in wanted]

        ids = {str(int(i)) for i in company.eia_op_ids if i is not None}
        matched = None
        match_basis: list[str] = []

        if id_col and ids:
            row_ids = df[id_col].map(self._clean_id)
            matched = df[row_ids.isin(ids)].copy()
            if matched is not None and not matched.empty:
                match_basis.append(f"utility IDs {sorted(ids)}")

        # If IDs are stale/missing, fall back to exact-ish operating-company
        # name matching. This specifically fixes cases such as National Grid,
        # where legacy registry IDs may not appear in the latest EIA workbook
        # but the operating utility names do.
        if (matched is None or matched.empty) and name_col and name_hints:
            target_names = [self._norm_name(n) for n in name_hints if self._norm_name(n)]
            row_names = df[name_col].map(self._norm_name)
            mask = row_names.map(lambda rn: self._name_matches(rn, target_names))
            matched = df[mask].copy()
            if matched is not None and not matched.empty:
                matched_names = sorted(set(str(x) for x in matched[name_col].dropna().astype(str).head(20).tolist()))
                match_basis.append(f"utility names {matched_names}")

        if matched is None or matched.empty:
            sample_cols = [c for c in [id_col, name_col] if c]
            sample = df[sample_cols].head(8).to_dict(orient="records") if sample_cols else df.head(8).to_dict(orient="records")
            return [make_failure(
                company=company.name,
                metric=m,
                reason=(f"no EIA Form 861 reliability rows matched IDs {sorted(ids)} "
                        f"or names {list(name_hints)}. Sample rows from workbook: {sample}"),
                attempts=attempts,
            ) for m in wanted]

        customer_col = self._find_customer_col(matched)
        weights = None
        if customer_col:
            try:
                weights = self._numeric(matched[customer_col])
            except Exception:
                weights = None

        results: list[DataPoint] = []
        for metric in wanted:
            if metric == "customers_served":
                if not customer_col:
                    results.append(make_failure(
                        company=company.name,
                        metric=metric,
                        reason="EIA reliability workbook did not expose a customer-count column this parser recognizes.",
                        attempts=attempts,
                        notes=f"Matched by: {'; '.join(match_basis) or 'n/a'}",
                    ))
                    continue
                raw_value = float(self._numeric(matched[customer_col]).sum())
                source_col = customer_col
            else:
                source_col = self._find_metric_col(matched, metric)
                if not source_col:
                    results.append(make_failure(
                        company=company.name,
                        metric=metric,
                        reason=f"EIA reliability workbook did not expose a {metric.upper()} column this parser recognizes.",
                        attempts=attempts,
                        notes=(f"Matched by: {'; '.join(match_basis) or 'n/a'}; "
                               f"columns: {list(matched.columns)[:40]}"),
                    ))
                    continue
                values = self._numeric(matched[source_col])
                if weights is not None and float(weights.fillna(0).sum()) > 0:
                    valid = values.notna() & weights.notna() & (weights > 0)
                    if valid.any():
                        raw_value = float((values[valid] * weights[valid]).sum() / weights[valid].sum())
                    else:
                        raw_value = float(values.dropna().mean())
                else:
                    raw_value = float(values.dropna().mean())

            if raw_value != raw_value:  # NaN check
                results.append(make_failure(
                    company=company.name,
                    metric=metric,
                    reason=f"EIA reliability rows matched but {metric} values were blank or non-numeric.",
                    attempts=attempts,
                    notes=f"Matched rows: {len(matched)}; source column: {source_col}; matched by: {'; '.join(match_basis)}",
                ))
                continue

            unit = METRICS[metric]["unit"]
            try:
                value = validate_value(metric, raw_value, unit)
            except ValidationFailure as ve:
                results.append(make_failure(
                    company=company.name,
                    metric=metric,
                    reason=f"EIA value rejected by validator: {ve.reason}",
                    attempts=attempts,
                    notes=f"Raw aggregate {raw_value} {unit}; source column: {source_col}; matched by: {'; '.join(match_basis)}",
                ))
                continue

            results.append(DataPoint(
                company=company.name,
                metric=metric,
                value=round(float(value), 3),
                unit=unit,
                year=f"FY{EIA861_YEAR}",
                source_url=EIA861_PAGE,
                source_name=f"{self.source_name} {EIA861_YEAR}",
                confidence_score=self.base_confidence,
                attempts=attempts,
                notes=(f"Matched {len(matched)} EIA reliability row(s) by "
                       f"{'; '.join(match_basis) or 'registry match'}. Source column: {source_col}. "
                       f"Reliability metrics are customer-weighted when customer counts are available."),
                source_type="Government/regulatory structured source",
                table="Reliability workbook",
                snippet=f"Matched by {match_basis}; column {source_col}",
                extraction_method="eia_861_reliability_zip",
                verification_status="Verified",
            ))

        return results

    def _load_reliability(self, attempts: list[ExtractionAttempt]):
        import pandas as pd

        if EiaReliabilityExtractor._cached_df is not None:
            return EiaReliabilityExtractor._cached_df

        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        if not CACHE_FILE.exists() or (time.time() - CACHE_FILE.stat().st_mtime) >= CACHE_TTL_SECONDS:
            last_error: Optional[Exception] = None
            for url in EIA861_URLS:
                try:
                    r, attempt = fetch(url, source=self.source_name, timeout=90, expect="any")
                    attempts.append(attempt)
                    CACHE_FILE.write_bytes(r.content)
                    break
                except FetchError as e:
                    attempts.append(e.attempt)
                    last_error = e
            else:
                raise RuntimeError(f"all EIA 861 download URLs failed: {last_error}")
        else:
            attempts.append(ExtractionAttempt(
                source=self.source_name,
                url=str(CACHE_FILE),
                method="CACHE",
                status_code=200,
                content_type="application/zip",
                response_bytes=CACHE_FILE.stat().st_size,
                response_preview="[cached EIA Form 861 ZIP]",
                selectors_matched=None,
                duration_ms=0,
                success=True,
            ))

        with zipfile.ZipFile(CACHE_FILE) as zf:
            names = zf.namelist()
            candidates = [n for n in names if n.lower().endswith((".xlsx", ".xls")) and "reliab" in n.lower()]
            if not candidates:
                candidates = [n for n in names if n.lower().endswith((".xlsx", ".xls"))]
            if not candidates:
                raise RuntimeError("EIA ZIP did not contain any Excel workbooks")

            best_df = None
            best_name = None
            best_sheet = None
            for name in candidates:
                raw = zf.read(name)
                xl = pd.ExcelFile(io.BytesIO(raw))
                sheet_names = list(xl.sheet_names)
                sheet_order = sorted(sheet_names, key=lambda s: 0 if "reliab" in str(s).lower() else 1)
                for sheet in sheet_order:
                    for header in range(0, 10):
                        try:
                            df = pd.read_excel(io.BytesIO(raw), sheet_name=sheet, header=header)
                        except Exception:
                            continue
                        df = df.dropna(how="all")
                        if df.empty:
                            continue
                        df.columns = [str(c).strip() for c in df.columns]
                        if (self._find_utility_id_col(df) or self._find_utility_name_col(df)) and any(
                            self._find_metric_col(df, m) for m in ("saidi", "saifi", "caidi")
                        ):
                            best_df = df
                            best_name = name
                            best_sheet = sheet
                            break
                    if best_df is not None:
                        break
                if best_df is not None:
                    break

        if best_df is None:
            raise RuntimeError(f"could not identify reliability table inside EIA ZIP; workbooks searched: {candidates[:10]}")

        log.info("Loaded EIA Form 861 reliability table from %s / %s with %d rows", best_name, best_sheet, len(best_df))
        EiaReliabilityExtractor._cached_df = best_df
        return best_df

    @staticmethod
    def _norm_col(col: object) -> str:
        return re.sub(r"[^a-z0-9]+", "", str(col).lower())

    @staticmethod
    def _clean_id(value: object) -> str:
        if value is None:
            return ""
        text = str(value).strip()
        if not text or text.lower() == "nan":
            return ""
        try:
            return str(int(float(text)))
        except Exception:
            return re.sub(r"\D+", "", text)

    @staticmethod
    def _numeric(series):
        import pandas as pd
        return pd.to_numeric(series.astype(str).str.replace(",", "", regex=False), errors="coerce")

    @staticmethod
    def _norm_name(value: object) -> str:
        text = str(value or "").lower()
        text = text.replace("&", " and ")
        text = re.sub(r"\b(company|corporation|corp|co|incorporated|inc|llc|ltd|the)\b", " ", text)
        text = re.sub(r"[^a-z0-9]+", " ", text)
        return re.sub(r"\s+", " ", text).strip()

    @classmethod
    def _name_matches(cls, row_name: str, targets: list[str]) -> bool:
        rn = cls._norm_name(row_name)
        if not rn:
            return False
        for target in targets:
            t = cls._norm_name(target)
            if not t:
                continue
            if rn == t or rn.startswith(t) or t.startswith(rn):
                return True
            # Require multi-token containment so a generic word like "national"
            # does not match unrelated rows.
            if len(t.split()) >= 2 and (t in rn or rn in t):
                return True
        return False

    @staticmethod
    def _company_name_hints(company: Company) -> tuple[str, ...]:
        explicit = tuple(getattr(company, "eia_utility_names", ()) or ())
        if explicit:
            return explicit
        # Last resort for custom companies: try the name and aliases, but this
        # is weaker and may fail if the legal utility name differs materially.
        return tuple([company.name, *getattr(company, "aliases", ())])

    def _find_utility_id_col(self, df) -> Optional[str]:
        for col in df.columns:
            n = self._norm_col(col)
            if n in {"utilitynumber", "utilityid", "utilitycode"}:
                return col
            if "utility" in n and ("number" in n or "id" in n or "code" in n):
                return col
        return None

    def _find_utility_name_col(self, df) -> Optional[str]:
        for col in df.columns:
            n = self._norm_col(col)
            if n in {"utilityname", "respondentname", "companyname"}:
                return col
            if "utility" in n and "name" in n:
                return col
        return None

    def _find_customer_col(self, df) -> Optional[str]:
        scored: list[tuple[int, str]] = []
        for col in df.columns:
            n = self._norm_col(col)
            if "customer" not in n:
                continue
            score = 0
            if "total" in n:
                score += 5
            if "number" in n or "count" in n:
                score += 4
            if "average" in n:
                score -= 2
            if "interrupt" in n or "saidi" in n or "saifi" in n:
                score -= 5
            scored.append((score, col))
        if not scored:
            return None
        scored.sort(reverse=True, key=lambda x: x[0])
        return scored[0][1]

    def _find_metric_col(self, df, metric: str) -> Optional[str]:
        token = metric.lower()
        scored: list[tuple[int, str]] = []
        for col in df.columns:
            n = self._norm_col(col)
            if token not in n:
                continue
            score = 10
            if "with" in n and ("med" in n or "majorevent" in n or "major" in n):
                score += 5
            if "without" in n or "womed" in n:
                score -= 3
            if "planned" in n:
                score -= 5
            if "minutes" in n and metric in {"saidi", "caidi"}:
                score += 1
            scored.append((score, col))
        if not scored:
            return None
        scored.sort(reverse=True, key=lambda x: x[0])
        return scored[0][1]


for m in EiaReliabilityExtractor.supplies_metrics:
    register(m, EiaReliabilityExtractor)
