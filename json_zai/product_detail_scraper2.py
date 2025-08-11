# product_detail_scraper_hardened_ex.py
# Full pipeline: Sheet → Selected → Fetch (3-fallback) → Transform (PDP→rows) → Orchestrate (concat+upload)

import re
import time
import random
import requests
import pandas as pd
import urllib.parse as urlparse
from typing import Optional, Tuple, List, Dict

from google_sheets_integration import upload_to_google_sheets, read_sheet_as_df

# -------------------------- Settings --------------------------
USER_AGENTS = [
    # өргөтгөсөн UA pool
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_6) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.6 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:127.0) Gecko/20100101 Firefox/127.0",
]
PROXIES = []  # ж: ["http://user:pass@host:port"]

RETRY_COUNT = 3
DELAY_RANGE = (1.5, 3.0)   # жирийн алдаанд
BACKOFF_BASE = 1.4         # 429/403/5xx дээр
BACKOFF_JITTER = (0.2, 0.6)

# product_list DF: Category fallback-д ашиглана
_PRODUCT_LIST_DF: Optional[pd.DataFrame] = None


# -------------------------- Helpers --------------------------
def get_random_user_agent() -> str:
    return random.choice(USER_AGENTS)

def get_random_proxy() -> Optional[dict]:
    if PROXIES:
        p = random.choice(PROXIES)
        return {"http": p, "https": p}
    return None

def clean_html(raw_html: Optional[str]) -> str:
    if raw_html is None:
        return ""
    return re.sub(r"<.*?>", "", raw_html).strip()

def coerce_bool_series(s: pd.Series) -> pd.Series:
    return s.astype(str).str.strip().str.lower().isin(["true", "1", "yes", "y", "✓"])

def extract_seo_id_from_url(url: str) -> Optional[str]:
    # ...-p08051216.html[?v=...] → 08051216
    if not isinstance(url, str):
        return None
    m = re.search(r"-p(\d+)\.html(?:\?.*)?$", url)
    return m.group(1) if m else None

def extract_v_params(url: str) -> dict:
    try:
        q = urlparse.urlsplit(str(url)).query
        params = dict(urlparse.parse_qsl(q))
        out = {}
        if "v1" in params: out["v1"] = params["v1"]
        if "v2" in params: out["v2"] = params["v2"]
        return out
    except Exception:
        return {}

def build_slug_ajax_url(product_url: str, extra_params: dict) -> Optional[str]:
    if not isinstance(product_url, str) or not product_url:
        return None
    base = product_url.split("?")[0]
    params = extract_v_params(product_url)
    params.update(extra_params or {})
    params["ajax"] = "true"
    return base + "?" + urlparse.urlencode(params)


# -------------------------- Sheet → Selected Products --------------------------
def get_selected_products_from_sheet(sheet_name: str = "product_list") -> List[dict]:
    """
    product_list sheet-ээс selected==TRUE мөрүүдийг уншаад:
      - discern Product ID  (Product ID)
      - Product URL (slug) → SEO Product ID, v1/v2
      - SEO Product ID (sheet дээр тусдаа байвал давуу)
    """
    df = read_sheet_as_df(sheet_name)
    if df is None or df.empty:
        print(f"⚠ '{sheet_name}' хоосон эсвэл уншиж чадсангүй.")
        return []

    df.columns = df.columns.str.strip()
    cols_lower = {c.lower(): c for c in df.columns}

    if "product id" not in cols_lower or "selected" not in cols_lower:
        raise ValueError(f"'{sheet_name}' sheet-д 'Product ID' болон 'selected' баганууд байх ёстой!")

    pid_col = cols_lower["product id"]
    sel_col = cols_lower["selected"]
    url_col = cols_lower.get("product url")
    seo_col = cols_lower.get("seo product id")  # байвал OK

    df_sel = df[coerce_bool_series(df[sel_col])].copy()
    if df_sel.empty:
        print("⚠ 'selected == TRUE' мөр алга.")
        return []

    out: List[dict] = []
    for _, r in df_sel.iterrows():
        discern_id = str(r[pid_col]).strip()
        url = str(r[url_col]).strip() if url_col and pd.notna(r[url_col]) else None

        seo_id = None
        if seo_col and pd.notna(r[seo_col]) and str(r[seo_col]).strip().lower() != "nan":
            seo_id = str(r[seo_col]).strip()
        if not seo_id and url:
            seo_id = extract_seo_id_from_url(url)

        v_params = extract_v_params(url) if url else {}

        out.append({
            "discern_id": discern_id or None,
            "seo_id": seo_id or None,
            "product_url": url,
            "v_params": v_params,   # {'v1': '...', 'v2': '...'}
        })

    print(f"✅ '{sheet_name}': selected==TRUE → {len(out)} мөр (discern+seo+slug)")
    return out
# (Таны эх хувилбартай ижил зорилго/багана нэршил) :contentReference[oaicite:4]{index=4} :contentReference[oaicite:5]{index=5}


# -------------------------- Fetch (3‑шатын fallback) --------------------------
def _request_json(url: str) -> dict:
    headers = {
        "User-Agent": get_random_user_agent(),
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://www.zara.cn/",
        "Accept-Language": "en-US,en;q=0.8,zh-CN;q=0.5",
    }
    proxy = get_random_proxy()
    resp = requests.get(url, headers=headers, proxies=proxy, timeout=25)
    resp.raise_for_status()
    return resp.json()

def _sleep_backoff(attempt: int):
    time.sleep(BACKOFF_BASE * (2 ** attempt) + random.uniform(*BACKOFF_JITTER))

def fetch_product_details_any(rec: dict) -> dict:
    """
      A) slug + ?ajax=true (+ v1/v2)
      B) /product-p{SEO}.html?ajax=true
      C) /product-p{discern}.html?ajax=true
    """
    tried: List[str] = []

    # A) slug
    if rec.get("product_url"):
        tried.append(build_slug_ajax_url(rec["product_url"], rec.get("v_params") or {}))
    # B) SEO
    if rec.get("seo_id"):
        tried.append(f"https://www.zara.cn/cn/en/product-p{rec['seo_id']}.html?ajax=true")
    # C) Discern
    if rec.get("discern_id"):
        tried.append(f"https://www.zara.cn/cn/en/product-p{rec['discern_id']}.html?ajax=true")

    last_err = None
    for url in [u for u in tried if u]:
        for attempt in range(RETRY_COUNT):
            try:
                return _request_json(url)
            except requests.HTTPError as e:
                code = getattr(e.response, "status_code", None)
                last_err = e
                # 404/410 → дараагийн хувилбар луу
                if code in (404, 410):
                    break
                # 429/403/5xx → экспоненциал backoff
                if code in (429, 403, 500, 502, 503, 504) and attempt < RETRY_COUNT - 1:
                    _sleep_backoff(attempt)
                elif attempt < RETRY_COUNT - 1:
                    time.sleep(random.uniform(*DELAY_RANGE))
            except Exception as e:
                last_err = e
                if attempt < RETRY_COUNT - 1:
                    time.sleep(random.uniform(*DELAY_RANGE))
        # дараагийн URL хувилбар руу
    if last_err:
        raise last_err
    return {}
# (Fallback дараалал/толгой хедер/прокси нь эх кодтой тохирч байна) :contentReference[oaicite:6]{index=6}


# -------------------------- Price / Images / Sizes --------------------------
def _num_from_price_obj(x) -> Optional[float]:
    if isinstance(x, (int, float)):
        return float(x)
    if isinstance(x, dict):
        for k in ("value", "currentRetail", "current", "amount"):
            v = x.get(k)
            if isinstance(v, (int, float)):
                return float(v)
    return None

def _extract_prices(product: dict, detail: dict) -> Tuple[Optional[float], Optional[float]]:
    """
    Янз бүрийн хэлбэртэй үнэ/хуучин үнэ → агрегатлаад cent→CNY (÷100) болгоно.
    """
    cur = old = None

    price = (product or {}).get("price")
    if price is not None:
        if isinstance(price, (int, float)):
            cur = float(price)
        elif isinstance(price, dict):
            cur = _num_from_price_obj(price)
            for k in ("oldRetail", "previous", "original", "oldValue"):
                v = price.get(k)
                if isinstance(v, (int, float)):
                    old = float(v); break
                if isinstance(v, dict):
                    nv = _num_from_price_obj(v)
                    if isinstance(nv, (int, float)):
                        old = nv; break

    if cur is None or old is None:
        colors = (detail or {}).get("colors") or []
        cur_cands, old_cands = [], []
        for c in colors:
            for sz in (c.get("sizes") or []):
                p = sz.get("price")
                if isinstance(p, (int, float)):
                    cur_cands.append(float(p))
                elif isinstance(p, dict):
                    nv = _num_from_price_obj(p)
                    if isinstance(nv, (int, float)):
                        cur_cands.append(nv)
                if isinstance(p, dict):
                    for k in ("oldRetail", "previous", "original", "oldValue"):
                        v = p.get(k)
                        if isinstance(v, (int, float)):
                            old_cands.append(float(v)); break
                        if isinstance(v, dict):
                            nv = _num_from_price_obj(v)
                            if isinstance(nv, (int, float)):
                                old_cands.append(nv); break
        if cur is None and cur_cands:
            cur = min(cur_cands)
        if old is None and old_cands:
            old = max(old_cands)

    cur = round(cur / 100, 2) if isinstance(cur, (int, float)) else None
    old = round(old / 100, 2) if isinstance(old, (int, float)) else None
    return cur, old
# (Таны эх логиктой адил агрегацийн зарчим) :contentReference[oaicite:7]{index=7}

def _strip_w_and_width(url: str) -> str:
    if not isinstance(url, str) or not url:
        return ""
    u = url.replace("{width}", "1024")
    # &w=... параметр цэвэрлэх
    base, q = u.split("?", 1) if "?" in u else (u, "")
    if not q:
        return base
    params = [(k, v) for (k, v) in urlparse.parse_qsl(q) if k.lower() != "w"]
    q2 = urlparse.urlencode(params)
    return base + (("?" + q2) if q2 else "")

def _images_from_color(color: dict) -> List[str]:
    out: List[str] = []
    for media in (color.get("xmedia") or []):
        if isinstance(media, dict) and media.get("type") == "image":
            u = media.get("url")
            if u:
                out.append(_strip_w_and_width(u))
    pdp = color.get("pdpMedia") or {}
    u = pdp.get("url")
    if u:
        out.append(_strip_w_and_width(u))
    # unique
    seen, uniq = set(), []
    for u in out:
        if u and u not in seen:
            seen.add(u); uniq.append(u)
    return uniq
# (Зургийн URL‑уудыг стандартчилж, давхардал арилгадаг) :contentReference[oaicite:8]{index=8}

def _sizes_from_color(color: dict) -> List[str]:
    sizes = []
    for sz in (color.get("sizes") or []):
        nm = sz.get("name")
        av = sz.get("availability")
        if nm:
            sizes.append(f"{nm} ({av})" if av else nm)
    return sizes
# :contentReference[oaicite:9]{index=9}

def _merge_sizes_with_meta(rows: List[Dict], meta_list: List[Dict]) -> None:
    if not meta_list:
        return
    meta_map: Dict[str, Dict[str, str]] = {}
    for m in meta_list:
        c = (m.get("colorName") or "").strip()
        s = (m.get("sizeName") or "").strip()
        av = (m.get("availability") or "").strip()
        if not c or not s:
            continue
        meta_map.setdefault(c, {})[s] = av
    for row in rows:
        c = (row.get("Color") or "").strip()
        if c in meta_map:
            sizes = row.get("Sizes Available", "")
            sizes_set = set([s.strip() for s in sizes.split(";") if s.strip()])
            for s, av in meta_map[c].items():
                label = f"{s} ({av})" if av else s
                if label not in sizes_set:
                    sizes_set.add(label)
            row["Sizes Available"] = "; ".join(sorted(sizes_set))
# (Таны баталгаажуулах логикийг хадгаллаа) :contentReference[oaicite:10]{index=10}


# -------------------------- Category Fallback (from sheet) --------------------------
def _fallback_category_from_sheet(product_id: str | int, seo_id: Optional[str], product_list_df: Optional[pd.DataFrame]) -> Tuple[Optional[str], Optional[str]]:
    if product_list_df is None or product_list_df.empty:
        return None, None
    df = product_list_df.copy()
    df.columns = df.columns.str.strip()
    cols = {c.lower(): c for c in df.columns}

    pid_col = cols.get("product id")
    seo_col = cols.get("seo product id") or cols.get("seo id")
    cat_id_col = cols.get("source category id") or cols.get("category id")
    cat_name_col = cols.get("source category name") or cols.get("category name")

    row = None
    if pid_col and (str(product_id) != "None"):
        r = df[df[pid_col].astype(str).str.strip() == str(product_id).strip()]
        if not r.empty:
            row = r.iloc[0]
    if row is None and seo_id and seo_col:
        r = df[df[seo_col].astype(str).str.strip() == str(seo_id).strip()]
        if not r.empty:
            row = r.iloc[0]

    if row is not None:
        return (
            str(row.get(cat_id_col)) if cat_id_col else None,
            str(row.get(cat_name_col)) if cat_name_col else None,
        )
    return None, None
# (Категори fallback зарчим нь ижил) :contentReference[oaicite:11]{index=11}


# -------------------------- Transform (PDP → rows) --------------------------
def process_product_details(json_data: dict) -> Optional[pd.DataFrame]:
    if not isinstance(json_data, dict) or "product" not in json_data:
        return None

    product = json_data["product"]
    detail = product.get("detail") or {}
    seo = json_data.get("seo") or {}
    category_info = json_data.get("category") or {}

    product_id = product.get("id")
    product_name = product.get("name") or ""

    # Үнэ/хөнгөлөлт
    current_price, old_price = _extract_prices(product, detail)
    discount_percentage = None
    if isinstance(current_price, (int, float)) and isinstance(old_price, (int, float)) and old_price > 0 and old_price > current_price:
        discount_percentage = round((old_price - current_price) * 100.0 / old_price, 2)

    # Категори PDP-ээс эсвэл Sheet-ээс
    category_id = category_info.get("id")
    category_name = category_info.get("name")
    if not category_id or not category_name:
        seo_id = seo.get("seoProductId")
        global _PRODUCT_LIST_DF
        if _PRODUCT_LIST_DF is not None:
            fb_id, fb_name = _fallback_category_from_sheet(product_id, seo_id, _PRODUCT_LIST_DF)
            category_id = category_id or fb_id
            category_name = category_name or fb_name

    # Тайлбар
    description = clean_html(
        detail.get("description") or detail.get("rawDescription") or seo.get("description") or ""
    ) or "N/A"

    # Найрлага
    composition_parts = []
    detailed = (detail.get("detailedComposition") or {}).get("parts") or []
    for part in detailed:
        part_name = part.get("description") or "Unknown Part"
        for comp in (part.get("components") or []):
            mat = comp.get("material") or "Unknown"
            pct = comp.get("percentage")
            composition_parts.append(f"{part_name}: {mat}{(' ' + str(pct)) if pct is not None else ''}")
    # exceptions байвал нэмэхийг хүсвэл энд нэмэж болно
    composition = "; ".join(composition_parts) if composition_parts else "N/A"

    # Өнгө бүрээр мөр
    rows: List[Dict] = []
    for color in (detail.get("colors") or []):
        color_name = color.get("name") or ""
        color_hex = color.get("hexCode") or ""
        color_id = color.get("id")
        images = _images_from_color(color)
        sizes_info = _sizes_from_color(color)

        display_reference = detail.get("displayReference")
        sku = ""
        if display_reference and color_id:
            sku = f"{display_reference}/{color_id}"
        else:
            sku = color.get("reference") or product.get("reference") or product.get("bundleProductReference") or ""

        rows.append({
            "Product ID": product_id,
            "Product Name": product_name,
            "Category ID": category_id or "",
            "Category Name": category_name or "",
            "Color": color_name,
            "Color Hex Code": color_hex,
            "SKU": sku,
            "Images URL": ", ".join(images),
            "Sizes Available": "; ".join(sizes_info),
            "Current Price": current_price if current_price is not None else "",
            "Old Price": old_price if old_price is not None else "",
            "Discount Percentage": discount_percentage if discount_percentage is not None else "",
            "Description": description,
            "Composition": composition,
        })

    # productMetaData[]-аар размер баталгаажуулалт
    _merge_sizes_with_meta(rows, json_data.get("productMetaData") or [])

    return pd.DataFrame(rows) if rows else None
# (Таны багана/логиктой нийцтэй) :contentReference[oaicite:12]{index=12}


# -------------------------- Orchestrator --------------------------
def scrape_product_details(selected_products: List[dict]) -> pd.DataFrame:
    """
    selected_products: [{"discern_id","seo_id","product_url","v_params"} ...]
    """
    all_details = pd.DataFrame()

    for rec in selected_products:
        label = rec.get("seo_id") or rec.get("discern_id") or rec.get("product_url")
        print(f"Боловсруулж байна: {label}")

        try:
            product_json = fetch_product_details_any(rec)
        except Exception as e:
            print(f"  - Алдаа: {e}")
            continue

        if product_json:
            df = process_product_details(product_json)
            if isinstance(df, pd.DataFrame) and not df.empty:
                all_details = pd.concat([all_details, df], ignore_index=True)
                print(f"  - {len(df)} өнгөний мөр нэмэгдлээ")
            else:
                print("  - Хоосон/парсинг алдаа")
        else:
            print("  - JSON хоосон")

        time.sleep(random.uniform(*DELAY_RANGE))

    if all_details.empty:
        print("ℹ️ Илгээх мөр алга (product_detailed).")
    else:
        upload_to_google_sheets(all_details, "product_detailed")
    return all_details
# (Эх orchestration урсгалтай адил; төгсгөлд upload guard нэмэв) :contentReference[oaicite:13]{index=13}


# -------------------------- Runner --------------------------
if __name__ == "__main__":
    # Category fallback-д ашиглах product_list-г ачаалъя
    _PRODUCT_LIST_DF = read_sheet_as_df("product_list")

    selected = get_selected_products_from_sheet("product_list")
    if not selected:
        print("⚠ Сонгогдсон бараа алга. 'product_list' дээр selected==TRUE эсэхээ шалгана уу.")
    else:
        details = scrape_product_details(selected)
        if not details.empty:
            print(f"Нийт {len(details)} мөр (өнгөний түвшин) амжилттай татагдлаа")
        else:
            print("Хоосон байна")
