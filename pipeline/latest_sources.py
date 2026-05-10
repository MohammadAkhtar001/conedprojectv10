"""
Latest-source discovery for public regulatory datasets.

The tool should prefer the newest official data, but official utility datasets
lag calendar year-end. These helpers discover the latest published files from
source pages and fall back to conservative defaults when the network is down.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Optional
from urllib.parse import urljoin

import requests

DEFAULT_EIA861_YEAR = 2024
DEFAULT_EGRID_YEAR = 2023
DEFAULT_EGRID_URL = "https://www.epa.gov/system/files/documents/2025-06/egrid2023_data_rev2.xlsx"

EIA861_PAGE = "https://www.eia.gov/electricity/data/eia861/"
EPA_EGRID_DETAILED_PAGE = "https://www.epa.gov/egrid/detailed-data"

CACHE_DIR = Path(os.environ.get("LATEST_SOURCE_CACHE_DIR", ".cache/latest_sources"))
CACHE_TTL_SECONDS = int(os.environ.get("LATEST_SOURCE_CACHE_TTL_SECONDS", str(7 * 24 * 3600)))

_HEADERS = {
    "User-Agent": os.environ.get("SEC_USER_AGENT", "Utility Benchmark Pipeline contact@example.com"),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}


def _auto_discover_enabled() -> bool:
    return os.environ.get("AUTO_DISCOVER_LATEST_DATA", "1").strip() not in {"0", "false", "False", "no"}


def _cache_get(name: str) -> Optional[dict]:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = CACHE_DIR / f"{name}.json"
    if not path.exists() or (time.time() - path.stat().st_mtime) > CACHE_TTL_SECONDS:
        return None
    try:
        return json.loads(path.read_text())
    except Exception:
        return None


def _cache_set(name: str, payload: dict) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        (CACHE_DIR / f"{name}.json").write_text(json.dumps(payload, indent=2))
    except Exception:
        pass


def _fetch_text(url: str, timeout: int = 8) -> str:
    r = requests.get(url, headers=_HEADERS, timeout=timeout)
    r.raise_for_status()
    return r.text


def latest_eia861_year(default: int = DEFAULT_EIA861_YEAR) -> int:
    """Return the latest final EIA-861 annual year.

    As of May 2026, EIA-861 final annual data is 2024; EIA-861M has monthly
    preliminary 2025 sales/customer data, but not final annual reliability.
    """
    env_year = os.environ.get("EIA861_YEAR", "").strip()
    if env_year:
        try:
            return int(env_year)
        except ValueError:
            pass
    if not _auto_discover_enabled():
        return default

    cached = _cache_get("eia861")
    if cached and cached.get("year"):
        try:
            return int(cached["year"])
        except Exception:
            pass

    try:
        html = _fetch_text(EIA861_PAGE)
        years = [int(y) for y in re.findall(r"\b(20\d{2})\s+final data\b", html, flags=re.I)]
        years += [int(y) for y in re.findall(r"f861(20\d{2})\.zip", html, flags=re.I)]
        if years:
            year = max(years)
            _cache_set("eia861", {"year": year, "source_page": EIA861_PAGE, "discovered_at": time.time()})
            return year
    except Exception:
        pass
    return default


def eia861_candidate_urls(year: int) -> list[str]:
    env_url = os.environ.get("EIA861_URL", "").strip()
    urls = [env_url] if env_url else []
    urls.extend([
        f"https://www.eia.gov/electricity/data/eia861/zip/f861{year}.zip",
        f"https://www.eia.gov/electricity/data/eia861/archive/zip/f861{year}.zip",
    ])
    return [u for u in urls if u]


def latest_egrid_dataset(default_year: int = DEFAULT_EGRID_YEAR, default_url: str = DEFAULT_EGRID_URL) -> tuple[int, str, str]:
    """Return (year, workbook_url, source_page) for the latest EPA eGRID file."""
    env_url = os.environ.get("EGRID_URL", "").strip()
    env_year = os.environ.get("EGRID_YEAR", "").strip()
    if env_url:
        try:
            year = int(env_year) if env_year else _year_from_text(env_url) or default_year
        except ValueError:
            year = _year_from_text(env_url) or default_year
        return year, env_url, "EGRID_URL environment override"

    if not _auto_discover_enabled():
        return default_year, default_url, EPA_EGRID_DETAILED_PAGE

    cached = _cache_get("egrid")
    if cached and cached.get("url") and cached.get("year"):
        try:
            return int(cached["year"]), str(cached["url"]), str(cached.get("source_page") or EPA_EGRID_DETAILED_PAGE)
        except Exception:
            pass

    try:
        html = _fetch_text(EPA_EGRID_DETAILED_PAGE)
        # Prefer anchor text like "Download eGRID2023 (xlsx)" and its href.
        anchors = re.findall(r'<a[^>]+href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', html, flags=re.I | re.S)
        candidates: list[tuple[int, str]] = []
        for href, label_html in anchors:
            label = re.sub(r"<[^>]+>", " ", label_html)
            blob = f"{label} {href}"
            if "egrid" not in blob.lower() or "xlsx" not in blob.lower():
                continue
            year = _year_from_text(blob)
            if year:
                candidates.append((year, urljoin(EPA_EGRID_DETAILED_PAGE, href)))
        if candidates:
            year, url = max(candidates, key=lambda x: x[0])
            _cache_set("egrid", {"year": year, "url": url, "source_page": EPA_EGRID_DETAILED_PAGE, "discovered_at": time.time()})
            return year, url, EPA_EGRID_DETAILED_PAGE
    except Exception:
        pass

    return default_year, default_url, EPA_EGRID_DETAILED_PAGE


def _year_from_text(text: str) -> Optional[int]:
    years = [int(y) for y in re.findall(r"(?:egrid|grid|data|rev|/)(20\d{2})", str(text), flags=re.I)]
    if not years:
        years = [int(y) for y in re.findall(r"\b(20\d{2})\b", str(text))]
    return max(years) if years else None
