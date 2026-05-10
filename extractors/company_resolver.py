"""
Company resolver.

The hand-curated company registry remains the source of truth for regulated
identifiers. This resolver adds two pragmatic layers for user-entered company
lists:

1. CUSTOM_COMPANY_JSON, so a deployment can add identifiers without editing
   source code.
2. Conservative SEC company-ticker lookup, so unknown public companies can at
   least get a CIK for SEC EDGAR metrics while EIA/FERC/IRS fields remain
   explicitly missing until the user adds them.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import fields
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Optional

import requests

from .company_registry import Company, REGISTRY, resolve as registry_resolve

SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
CACHE_DIR = Path(os.environ.get("COMPANY_RESOLVER_CACHE_DIR", ".cache/company_resolver"))
SEC_TICKERS_CACHE = CACHE_DIR / "company_tickers.json"
CACHE_TTL_SECONDS = int(os.environ.get("COMPANY_RESOLVER_CACHE_TTL_SECONDS", str(30 * 24 * 3600)))


def resolve_company(name: str) -> Optional[Company]:
    """Resolve a user-entered company name to a Company object.

    The returned Company may be partial. If only a CIK is resolved, non-SEC
    extractors will still return transparent failures asking for EIA/FERC/IRS
    identifiers.
    """
    cleaned = (name or "").strip()
    if not cleaned:
        return None

    direct = registry_resolve(cleaned)
    if direct:
        return direct

    custom = _resolve_custom(cleaned)
    if custom:
        return custom

    sec = _resolve_sec_ticker(cleaned)
    if sec:
        return sec

    return None


def _resolve_custom(name: str) -> Optional[Company]:
    raw = os.environ.get("CUSTOM_COMPANY_JSON", "").strip()
    if not raw:
        return None
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return None

    entries: list[dict[str, Any]] = []
    if isinstance(payload, dict):
        # Accept either {"companies": [...]} or {"short_name": {fields...}}
        if isinstance(payload.get("companies"), list):
            entries = [e for e in payload["companies"] if isinstance(e, dict)]
        else:
            for key, val in payload.items():
                if isinstance(val, dict):
                    merged = {"name": key, **val}
                    entries.append(merged)
    elif isinstance(payload, list):
        entries = [e for e in payload if isinstance(e, dict)]

    target = _norm(name)
    for entry in entries:
        names = [entry.get("name", ""), *(entry.get("aliases") or [])]
        if any(_norm(n) == target for n in names if n):
            return _company_from_mapping(entry)
    return None


def _company_from_mapping(entry: dict[str, Any]) -> Company:
    allowed = {f.name for f in fields(Company)}
    data = {k: v for k, v in entry.items() if k in allowed}
    data["name"] = entry.get("canonical_name") or data.get("name") or entry.get("name") or "Custom Company"
    data["aliases"] = tuple(data.get("aliases") or entry.get("aliases") or ())
    data["is_integrated_generator"] = bool(data.get("is_integrated_generator", entry.get("is_integrated_generator", False)))
    data["cik"] = _pad_cik(data.get("cik", entry.get("cik")))
    data["foundation_ein"] = data.get("foundation_ein", entry.get("foundation_ein"))
    data["foundation_name"] = data.get("foundation_name", entry.get("foundation_name"))
    data["eia_op_ids"] = tuple(int(x) for x in (data.get("eia_op_ids") or entry.get("eia_op_ids") or ()) if str(x).strip())
    data["eia_utility_names"] = tuple(data.get("eia_utility_names") or entry.get("eia_utility_names") or ())
    data["egrid_operator_names"] = tuple(data.get("egrid_operator_names") or entry.get("egrid_operator_names") or ())
    data["state_puc_codes"] = tuple(data.get("state_puc_codes") or entry.get("state_puc_codes") or ())
    data["ferc_respondent_ids"] = tuple(int(x) for x in (data.get("ferc_respondent_ids") or entry.get("ferc_respondent_ids") or ()) if str(x).strip())
    data["notes"] = data.get("notes") or entry.get("notes") or "Custom company from CUSTOM_COMPANY_JSON."
    return Company(**data)


def _resolve_sec_ticker(name: str) -> Optional[Company]:
    payload = _load_sec_tickers()
    if not payload:
        return None

    target = _norm(name)
    best: tuple[float, dict[str, Any]] | None = None
    for row in payload:
        title = row.get("title") or ""
        ticker = row.get("ticker") or ""
        candidates = [_norm(title), _norm(ticker)]
        exact = target in candidates
        score = 1.0 if exact else max(SequenceMatcher(None, target, c).ratio() for c in candidates if c)
        if best is None or score > best[0]:
            best = (score, row)

    if not best or best[0] < 0.92:
        return None

    row = best[1]
    cik = _pad_cik(row.get("cik_str"))
    title = str(row.get("title") or name).title()
    ticker = str(row.get("ticker") or "").upper()
    return Company(
        name=title,
        aliases=(name, ticker) if ticker else (name,),
        is_integrated_generator=False,
        cik=cik,
        foundation_ein=None,
        foundation_name=None,
        eia_op_ids=(),
        eia_utility_names=(title,),
        egrid_operator_names=(),
        state_puc_codes=(),
        ferc_respondent_ids=(),
        notes=("Auto-resolved SEC CIK from SEC company_tickers.json. "
               "Add EIA/FERC/IRS identifiers via CUSTOM_COMPANY_JSON for reliability, "
               "operating, emissions, and philanthropy metrics."),
    )


def _load_sec_tickers() -> list[dict[str, Any]]:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    if SEC_TICKERS_CACHE.exists() and (time.time() - SEC_TICKERS_CACHE.stat().st_mtime) < CACHE_TTL_SECONDS:
        try:
            data = json.loads(SEC_TICKERS_CACHE.read_text())
            return list(data.values()) if isinstance(data, dict) else data
        except Exception:
            pass

    ua = os.environ.get("SEC_USER_AGENT", "Utility Benchmark Pipeline contact@example.com")
    try:
        r = requests.get(SEC_TICKERS_URL, headers={"User-Agent": ua}, timeout=15)
        if r.status_code != 200:
            return []
        SEC_TICKERS_CACHE.write_text(r.text)
        data = r.json()
        return list(data.values()) if isinstance(data, dict) else data
    except Exception:
        return []


def _pad_cik(value: object) -> Optional[str]:
    if value is None or str(value).strip() == "":
        return None
    try:
        return str(int(float(str(value)))).zfill(10)
    except Exception:
        text = re.sub(r"\D+", "", str(value))
        return text.zfill(10) if text else None


def _norm(text: object) -> str:
    text = str(text or "").lower()
    text = text.replace("&", " and ")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    text = re.sub(r"\b(inc|incorporated|corp|corporation|company|co|llc|ltd|plc|the)\b", " ", text)
    return re.sub(r"\s+", " ", text).strip()


# Backwards-compatible alias for callers that import resolve.
resolve = resolve_company
