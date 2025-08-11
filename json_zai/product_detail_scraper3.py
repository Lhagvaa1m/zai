#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
product_detail_scraper3_fixed.py — Google Sheets integrated + robust Zara AJAX fetch
-------------------------------------------------------------------------------
- Uses your google_sheets_integration.py + credentials.json (no GOOGLE_SHEET_ID env var)
- Reads selected rows from sheet "Zara Product Data" → tab "product_list"
- Prepares slug, seo_id, discern_id, v1/v2 (parses from URL if missing)
- Fetch PDP JSON with 4-step fallback (A→B→C→D) and retry with jitter
- Sends XHR-friendly headers and referer; accepts JSON explicitly
- Transforms PDP → per-color rows (price/discount, sizes, images, SKU, composition)
- Uploads to tab "product_detailed"

Run:
    pip install requests pandas gspread
    python product_detail_scraper3_fixed.py

Files required in the same folder:
    - google_sheets_integration.py  (the fixed version that uses gspread.service_account)
    - credentials.json               (your service account key)

Optional env vars for proxy:
    - HTTP_PROXY, HTTPS_PROXY
"""
from __future__ import annotations
import os
import re
import json
import time
import math
import random
import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import requests
import pandas as pd
from urllib.parse import urlparse, parse_qs, urlsplit, urlunsplit, urlencode

# Google Sheets helpers (your module)
from google_sheets_integration import read_sheet_as_df, upload_to_google_sheets

# -----------------------------
# Logging
# -----------------------------
logging.basicConfig(
    level=logging.INFO,  # set to logging.DEBUG for deeper HTTP diagnostics
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("zara-detail-scraper3-fixed")

# -----------------------------
# Config
# -----------------------------
ZARA_BASE = os.getenv("ZARA_BASE", "https://www.zara.cn/cn/en")
RETRY_COUNT = 3
RETRY_BASE_DELAY = 1.2  # seconds
TIMEOUT = 20  # seconds

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
    "X-Requested-With": "XMLHttpRequest",
    "Referer": "https://www.zara.cn/",
}

# Global cache of product_list (for category fallback)
_PRODUCT_LIST_DF: Optional[pd.DataFrame] = None

# -----------------------------
# Utilities
# -----------------------------
HTML_TAGS_RE = re.compile(r"<.*?>")
SEO_FROM_URL_RE = re.compile(r"-p(\d+)\.html", re.I)
SLUG_FROM_URL_RE = re.compile(r"https?://[^/]+/(.+?)-p\d+\.html", re.I)


def clean_html(text: Optional[str]) -> str:
    if not text:
        return ""
    return re.sub(HTML_TAGS_RE, "", text).strip()


def safe_get(d: Dict, path: List[Any], default=None):
    cur = d
    for key in path:
        if isinstance(key, int):
            if isinstance(cur, list) and 0 <= key < len(cur):
                cur = cur[key]
            else:
                return default
        else:
            if isinstance(cur, dict) and key in cur:
                cur = cur[key]
            else:
                return default
    return cur

# -----------------------------
# Sheet → selected products
# -----------------------------
@dataclass
class SelectedItem:
    product_url: str
    seo_id: Optional[str]
    discern_id: Optional[str]
    slug: Optional[str]
    v1: Optional[str]
    v2: Optional[str]
    # optional category context
    category_id: Optional[str] = None
    category_name: Optional[str] = None
    section_name: Optional[str] = None


def extract_seo_id_from_url(url: str) -> Optional[str]:
    m = SEO_FROM_URL_RE.search(url or "")
    return m.group(1) if m else None


def extract_slug_from_url(url: str) -> Optional[str]:
    m = SLUG_FROM_URL_RE.search(url or "")
    return m.group(1) if m else None


def get_selected_products_from_sheet(tab_name: str = "product_list") -> List[SelectedItem]:
    global _PRODUCT_LIST_DF
    df = read_sheet_as_df(tab_name)
    _PRODUCT_LIST_DF = df.copy()

    # normalize headers
    df.columns = [str(c).strip().lower() for c in df.columns]

    if "selected" not in df.columns:
        raise KeyError("Column 'selected' not found in product_list sheet.")

    sel = df[df["selected"].astype(str).str.lower().isin(["true", "yes", "1"])].copy()
    if sel.empty:
        logger.warning("No selected rows found in product_list.")
        return []

    items: List[SelectedItem] = []
    for _, row in sel.reset_index(drop=True).iterrows():
        url = (row.get("product_url") or row.get("url") or "").strip()
        seo = (row.get("seo_id") or "").strip()
        discern = (row.get("discern_id") or row.get("product_id") or row.get("id") or "").strip()
        v1 = (row.get("v1") or "").strip() or None
        v2 = (row.get("v2") or "").strip() or None
        slug = extract_slug_from_url(url)

        # If v1/v2 missing, try parse from URL query
        if url and (not v1 or not v2):
            qs = parse_qs(urlparse(url).query)
            v1 = v1 or (qs.get("v1", [None])[0])
            v2 = v2 or (qs.get("v2", [None])[0])

        # Backfill seo from URL if missing
        if not seo:
            seo = extract_seo_id_from_url(url) or None
        # Backfill discern from seo when missing
        if not discern and seo:
            discern = seo

        items.append(
            SelectedItem(
                product_url=url,
                seo_id=seo or None,
                discern_id=discern or None,
                slug=slug,
                v1=v1,
                v2=v2,
                category_id=str(row.get("category_id")) if row.get("category_id") else None,
                category_name=str(row.get("category_name")) if row.get("category_name") else None,
                section_name=str(row.get("section_name")) if row.get("section_name") else None,
            )
        )

    logger.info(f"Selected items: {len(items)}")
    return items

# -----------------------------
# HTTP helpers & fallback fetch
# -----------------------------
class FetchAbort(Exception):
    pass


def _http_get_json(url: str, session: Optional[requests.Session] = None, referer: Optional[str] = None) -> Tuple[int, Optional[Dict]]:
    sess = session or requests.Session()
    proxies = {
        "http": os.getenv("HTTP_PROXY"),
        "https": os.getenv("HTTPS_PROXY"),
    }
    headers = dict(HEADERS)
    if referer:
        headers["Referer"] = referer
    resp = sess.get(url, headers=headers, timeout=TIMEOUT, proxies=proxies, allow_redirects=True)
    status = resp.status_code
    if status == 200:
        try:
            return status, resp.json()
        except Exception:
            txt = resp.text
            s = txt.find("{")
            e = txt.rfind("}")
            if s != -1 and e != -1 and e > s:
                return status, json.loads(txt[s : e + 1])
    snippet = (resp.text or "")[:200].replace("\n", " ")
    logger.debug(f"HTTP {status} for {url} | body: {snippet}")
    return status, None


def _build_url_A(item: SelectedItem) -> Optional[str]:
    # slug URL + ?ajax=true (+v1/v2). Fallback to original URL when no slug
    if item.slug:
        base = f"{ZARA_BASE}/{item.slug}-p{item.discern_id or item.seo_id}.html"
    elif item.product_url:
        base = item.product_url
    else:
        return None
    params = ["ajax=true"]
    if item.v1:
        params.append(f"v1={item.v1}")
    if item.v2:
        params.append(f"v2={item.v2}")
    return base + ("?" + "&".join(params))


def _build_url_B(item: SelectedItem) -> Optional[str]:
    if not item.seo_id:
        return None
    return f"{ZARA_BASE}/product-p{item.seo_id}.html?ajax=true"


def _build_url_C(item: SelectedItem) -> Optional[str]:
    if not item.discern_id:
        return None
    return f"{ZARA_BASE}/product-p{item.discern_id}.html?ajax=true"


def _build_url_D(item: SelectedItem) -> Optional[str]:
    # Original product_url + ensure ajax=true (+ v1/v2)
    if not item.product_url:
        return None
    parts = list(urlsplit(item.product_url))
    q = parse_qs(parts[3])
    q["ajax"] = ["true"]
    if item.v1 and "v1" not in q:
        q["v1"] = [item.v1]
    if item.v2 and "v2" not in q:
        q["v2"] = [item.v2]
    parts[3] = urlencode({k: v[0] for k, v in q.items()})
    return urlunsplit(parts)


def fetch_product_details_any(item: SelectedItem) -> Dict:
    session = requests.Session()

    attempts: List[Tuple[str, Optional[str]]] = [
        ("A", _build_url_A(item)),
        ("B", _build_url_B(item)),
        ("C", _build_url_C(item)),
        ("D", _build_url_D(item)),
    ]

    for label, url in attempts:
        if not url:
            continue
        logger.info(f"Fetching [{label}] {url}")
        referer = item.product_url or ZARA_BASE
        for attempt in range(1, RETRY_COUNT + 1):
            try:
                status, data = _http_get_json(url, session=session, referer=referer)
                if status in (404, 410):
                    logger.warning(f"[{label}] {status} → fallback next.")
                    break  # next fallback
                if status != 200 or data is None:
                    raise RuntimeError(f"HTTP {status}")
                return data
            except Exception as e:
                if attempt >= RETRY_COUNT:
                    logger.error(f"[{label}] final attempt failed: {e}")
                    break
                delay = RETRY_BASE_DELAY * (1 + random.random()) * attempt
                logger.warning(f"[{label}] attempt {attempt} failed: {e} → retry in {delay:.2f}s")
                time.sleep(delay)

    raise FetchAbort("All fallbacks exhausted for item.")

# -----------------------------
# Transform (PDP → rows)
# -----------------------------

def _yuan(cents: Optional[float | int]) -> Optional[float]:
    if cents is None or (isinstance(cents, float) and math.isnan(cents)):
        return None
    try:
        return round(float(cents) / 100.0, 2)
    except Exception:
        return None


def _collect_composition(detail: Dict[str, Any]) -> str:
    parts = safe_get(detail, ["detailedComposition", "parts"], []) or []
    out: List[str] = []
    for p in parts:
        part_name = p.get("description") or "PART"
        for comp in p.get("components", []) or []:
            mat = comp.get("material") or "material"
            pct = comp.get("percentage") or ""
            out.append(f"{part_name}: {mat} {pct}")
    exceptions = safe_get(detail, ["detailedComposition", "exceptions"], []) or []
    for ex in exceptions:
        if ex:
            out.append(f"Other: {ex}")
    return "; ".join(out) if out else "N/A"


def _collect_related(product: Dict[str, Any]) -> str:
    out: List[str] = []
    for key in ("bundleProducts", "similarProducts"):
        arr = product.get(key) or []
        if isinstance(arr, list):
            for rp in arr:
                rp_id = rp.get("id")
                rp_name = rp.get("name")
                url = f"{ZARA_BASE}/product-p{rp_id}.html" if rp_id else ""
                out.append(f"ID: {rp_id}, Name: {rp_name}, URL: {url}")
    return "; ".join(out)


def process_product_details(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    product = data.get("product", {})
    detail = product.get("detail", {})

    # Base fields
    category = data.get("category", {}) or {}
    base_category_id = category.get("id") or safe_get(data, ["productMetaData", 0, "categoryId"]) or None
    base_category_name = category.get("name")
    base_section_name = category.get("sectionName")

    base_product_name = product.get("name")
    base_product_id = product.get("id")
    base_display_reference = safe_get(product, ["detail", "displayReference"]) or product.get("reference")

    # Description fallback chain
    desc = (
        safe_get(detail, ["description"]) or
        safe_get(detail, ["rawDescription"]) or
        safe_get(data, ["seo", "description"]) or
        safe_get(data, ["productMetaData", 0, "description"]) or
        ""
    )
    base_description = clean_html(desc) or "N/A"

    # Composition & related
    base_composition = _collect_composition(detail)
    related = _collect_related(product)

    # Slug for URL
    product_name = (base_product_name or "product").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", product_name).strip("-")

    # Colors map → images
    color_details_map: Dict[str, Dict[str, str]] = {}
    for c in (safe_get(product, ["detail", "colors"], []) or []):
        name = c.get("name")
        hexcode = c.get("hexCode")
        images: List[str] = []
        for xm in c.get("xmedia", []) or []:
            if xm.get("type") == "image" and xm.get("url"):
                url = xm["url"]
                if "{width}" in url:
                    url = url.split("&w=")[0]
                images.append(url)
        if name:
            color_details_map[name] = {
                "hexCode": hexcode or "",
                "images_url": ", ".join(images),
            }

    rows: List[Dict[str, Any]] = []

    def finalize_price_fields(prices: List[Optional[int]], olds: List[Optional[int]], fallback_price: Optional[int], fallback_old: Optional[int]):
        p = min([x for x in prices if x is not None], default=fallback_price)
        o = max([x for x in olds if x is not None], default=fallback_old)
        disc_pct = disp_pct = disc_label = None
        is_on_sale = None
        if p is not None and o is not None and o > p:
            val = round(((o - p) / o) * 100.0, 2)
            disc_pct = val
            disp_pct = int(round(val))
            disc_label = f"-{disp_pct}%"
            is_on_sale = True
        return _yuan(o), _yuan(p), disc_pct, disp_pct, disc_label, is_on_sale

    colors = safe_get(product, ["detail", "colors"], []) or []
    if colors:
        for c in colors:
            color_name = c.get("name")
            color_hex = c.get("hexCode")
            color_id = c.get("id")
            images_url = color_details_map.get(color_name, {}).get("images_url", "")

            prices: List[Optional[int]] = []
            olds: List[Optional[int]] = []
            sizes_str_list: List[str] = []

            for s in c.get("sizes", []) or []:
                nm = s.get("name")
                av = s.get("availability")
                if nm and av:
                    sizes_str_list.append(f"{nm} ({av})")
                prices.append(s.get("price"))
                olds.append(s.get("oldPrice"))

            fallback_price = safe_get(product, ["price", "currentRetail"]) or product.get("currentRetail")
            fallback_old = safe_get(product, ["price", "oldRetail"]) or product.get("oldRetail")
            old_price, price, disc_pct, disp_pct, disc_label, is_on_sale_calc = finalize_price_fields(
                prices, olds, fallback_price, fallback_old
            )

            # Product-level flag overrides, if present
            is_on_sale = safe_get(product, ["price", "isOnSale"]) if safe_get(product, ["price"]) else product.get("isOnSale")
            if is_on_sale is None:
                is_on_sale = is_on_sale_calc

            # SKU format displayReference/color_id, else fallbacks
            sku = f"{base_display_reference}/{color_id}" if (base_display_reference and color_id) else (
                c.get("reference") or product.get("reference") or base_display_reference
            )

            # Build product URL
            parent_id = data.get("parentId") or safe_get(product, ["bundleProductParents", 0, "id"])
            product_id = base_product_id
            url = None
            if product_id and parent_id:
                url = f"{ZARA_BASE}/{slug}-p{product_id}.html?v1={parent_id}"
            elif product_id:
                url = f"{ZARA_BASE}/{slug}-p{product_id}.html"

            row = {
                "category_id": base_category_id,
                "category_name": base_category_name,
                "section_name": base_section_name,
                "product_name": base_product_name,
                "product_id": base_product_id,
                "old_price": old_price,
                "price": price,
                "discount_percentage": disc_pct,
                "display_discount_percentage": disp_pct,
                "discount_label": disc_label,
                "sku": sku,
                "sizes_available_by_color": "; ".join(sizes_str_list),
                "description": base_description,
                "composition": base_composition,
                "is_on_sale": is_on_sale,
                "images_url": images_url,
                "color": color_name,
                "color_hex_code": color_hex,
                "product_url": url,
                "related_products": related,
            }
            rows.append(row)

    if not rows:
        # Fallback single row when colors/sizes are absent
        images: List[str] = []
        for xm in product.get("xmedia", []) or []:
            if xm.get("mediaType") == "PRODUCT_XMEDIA_IMAGE" and xm.get("url"):
                images.append(xm["url"])
        for xm in product.get("bundleProductImage", []) or []:
            if xm.get("url"):
                images.append(xm["url"])

        price_obj = product.get("price", {}) or {}
        p = price_obj.get("currentRetail")
        o = price_obj.get("oldRetail")
        disc_pct = disp_pct = disc_label = None
        is_on_sale = price_obj.get("isOnSale") if price_obj else product.get("isOnSale")
        if p is not None and o is not None and o > p:
            val = round(((o - p) / o) * 100.0, 2)
            disc_pct = val
            disp_pct = int(round(val))
            disc_label = f"-{disp_pct}%"
            is_on_sale = True if is_on_sale is None else is_on_sale

        rows.append({
            "category_id": base_category_id,
            "category_name": base_category_name,
            "section_name": base_section_name,
            "product_name": base_product_name,
            "product_id": base_product_id,
            "old_price": _yuan(o),
            "price": _yuan(p),
            "discount_percentage": disc_pct,
            "display_discount_percentage": disp_pct,
            "discount_label": disc_label,
            "sku": base_display_reference or product.get("reference"),
            "sizes_available_by_color": "",
            "description": base_description,
            "composition": base_composition,
            "is_on_sale": is_on_sale if is_on_sale is not None else False,
            "images_url": ", ".join(images),
            "color": None,
            "color_hex_code": None,
            "product_url": None,
            "related_products": related,
        })

    # Category fallbacks from product_list if missing
    if _PRODUCT_LIST_DF is not None and rows:
        for r in rows:
            if not r.get("category_id"):
                pid = r.get("product_id")
                if pid is not None:
                    m = _PRODUCT_LIST_DF[_PRODUCT_LIST_DF.astype(str).apply(lambda x: x.str.contains(str(pid))).any(axis=1)]
                    if not m.empty:
                        first = m.iloc[0]
                        r["category_id"] = first.get("category_id") or r.get("category_id")
                        r["category_name"] = first.get("category_name") or r.get("category_name")
                        r["section_name"] = first.get("section_name") or r.get("section_name")

    return rows

# -----------------------------
# Orchestration
# -----------------------------

def scrape_product_details():
    items = get_selected_products_from_sheet("product_list")
    if not items:
        logger.warning("Nothing to scrape (no selected items). Exiting.")
        return

    all_rows: List[Dict[str, Any]] = []
    for idx, it in enumerate(items, start=1):
        try:
            data = fetch_product_details_any(it)
            rows = process_product_details(data)
            # attach sheet category context if missing
            for r in rows:
                if it.category_id and not r.get("category_id"):
                    r["category_id"] = it.category_id
                if it.category_name and not r.get("category_name"):
                    r["category_name"] = it.category_name
                if it.section_name and not r.get("section_name"):
                    r["section_name"] = it.section_name
            all_rows.extend(rows)
            logger.info(f"[{idx}/{len(items)}] OK → rows +{len(rows)}")
        except FetchAbort as e:
            logger.error(f"[{idx}/{len(items)}] Fetch failed: {e}")
        except Exception as e:
            logger.exception(f"[{idx}/{len(items)}] Unexpected error: {e}")

    if not all_rows:
        logger.warning("No rows produced. Nothing to upload.")
        return

    df = pd.DataFrame(all_rows)

    # Reorder columns for consistency
    desired_cols = [
        "category_id", "category_name", "section_name",
        "product_name", "product_id",
        "old_price", "price",
        "discount_percentage", "display_discount_percentage", "discount_label",
        "sku", "sizes_available_by_color",
        "description", "composition",
        "is_on_sale", "images_url",
        "color", "color_hex_code",
        "product_url", "related_products",
    ]
    for c in desired_cols:
        if c not in df.columns:
            df[c] = None
    df = df[desired_cols]

    ok = upload_to_google_sheets(df, "product_detailed")
    if ok:
        logger.info(f"Uploaded {len(df)} rows to sheet: product_detailed")
    else:
        logger.error("Upload to Google Sheets failed.")


if __name__ == "__main__":
    scrape_product_details()
