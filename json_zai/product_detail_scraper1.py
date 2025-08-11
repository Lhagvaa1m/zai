# product_details_scraper_hardened.py

import pandas as pd
import requests
import re
import time
import random
import urllib.parse as urlparse

from google_sheets_integration import upload_to_google_sheets, read_sheet_as_df

# -------------------------- Settings --------------------------
USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Safari/605.1.15",
]
PROXIES = []  # ж: ["http://user:pass@host:port"]

RETRY_COUNT = 2
DELAY_RANGE = (1.5, 3.0)

# product_list DF-г нэг удаа ачаалчхаад, category fallback-д ашиглая
_PRODUCT_LIST_DF = None


# -------------------------- Helpers --------------------------
def get_random_user_agent():
    return random.choice(USER_AGENTS)

def get_random_proxy():
    if PROXIES:
        p = random.choice(PROXIES)
        return {"http": p, "https": p}
    return None

def clean_html(raw_html):
    if raw_html is None:
        return ""
    return re.sub(r"<.*?>", "", raw_html).strip()

def coerce_bool_series(s: pd.Series) -> pd.Series:
    return (
        s.astype(str).str.strip().str.lower()
         .isin(["true", "1", "yes", "y", "✓"])
    )

def extract_seo_id_from_url(url: str) -> str | None:
    # ...-p08051216.html -> 08051216
    if not isinstance(url, str):
        return None
    m = re.search(r"-p(\d+)\.html", url)
    return m.group(1) if m else None

def extract_v_params(url: str) -> dict:
    """Extract v1/v2 from product URL if present."""
    try:
        q = urlparse.urlsplit(str(url)).query
        params = dict(urlparse.parse_qsl(q))
        out = {}
        if "v1" in params: out["v1"] = params["v1"]
        if "v2" in params: out["v2"] = params["v2"]
        return out
    except Exception:
        return {}

def build_slug_ajax_url(product_url: str, extra_params: dict) -> str | None:
    """Convert normal PDP slug URL to ajax=true + keep v1/v2 if any."""
    if not isinstance(product_url, str) or not product_url:
        return None
    base = product_url.split("?")[0]
    params = extract_v_params(product_url)
    params.update(extra_params or {})
    params["ajax"] = "true"
    return base + "?" + urlparse.urlencode(params)


# -------------------------- Sheet → Selected Products --------------------------
def get_selected_products_from_sheet(sheet_name="product_list"):
    """
    product_list sheet-ээс selected==TRUE мөрүүдийг уншаад:
      - discern Product ID  (Product ID)
      - Product URL (slug)  → SEO Product ID, v1/v2
      - SEO Product ID (sheet дээр тусдаа байвал давуу авна)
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

    out = []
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


# -------------------------- Fetch --------------------------
def _request_json(url: str):
    headers = {
        "User-Agent": get_random_user_agent(),
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://www.zara.cn/",
        "Accept-Language": "en-US,en;q=0.8,zh-CN;q=0.5",
    }
    proxy = get_random_proxy()
    resp = requests.get(url, headers=headers, proxies=proxy, timeout=20)
    resp.raise_for_status()
    return resp.json()

def fetch_product_details_any(rec: dict):
    """
    Фоллбэк дараалал:
      A) slug URL + ?ajax=true (+ v1/v2 байвал хамт)
      B) /product-p{SEO}.html?ajax=true
      C) /product-p{discern}.html?ajax=true
    """
    tried = []

    # A) slug + ajax=true (+v)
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
                # 404/410 → шууд дараагийн URL хувилбар луу
                last_err = e
                if code in (404, 410):
                    break
                if attempt < RETRY_COUNT - 1:
                    time.sleep(random.uniform(*DELAY_RANGE))
            except Exception as e:
                last_err = e
                if attempt < RETRY_COUNT - 1:
                    time.sleep(random.uniform(*DELAY_RANGE))
        # дараагийн хувилбар руу шилжинэ
    if last_err:
        raise last_err
    return None


# -------------------------- Price/Images/Sizes --------------------------
def _extract_prices(product: dict, detail: dict) -> tuple[float | None, float | None]:
    """
    Zara PDP JSON-ийн үнэ янз бүрийн хэлбэрээр ирдэг:
      - product.price нь dict эсвэл шууд тоо байж болно
      - sizes[].price нь dict эсвэл шууд тоо байж болно
    Энэ функц бүх хувилбарыг найдвартай барина.
    Буцаахдаа cent -> CNY хөрвүүлж (÷100) буцаана.
    """
    def _num(x):
        """dict эсвэл тооноос numeric value-г сугална."""
        if isinstance(x, (int, float)):
            return x
        if isinstance(x, dict):
            # Олон хувилбар: current/old хоёуланг нь барих боломжтой түлхүүрүүд
            for k in ("value", "currentRetail", "current", "amount"):
                v = x.get(k)
                if isinstance(v, (int, float)):
                    return v
        return None

    cur = old = None

    # 1) product.price-ээс авах (dict эсвэл тоо байж болно)
    price = (product or {}).get("price")
    if price is not None:
        if isinstance(price, (int, float)):
            cur = price
        elif isinstance(price, dict):
            # current
            cur = _num(price)
            # old
            for k in ("oldRetail", "previous", "original", "oldValue"):
                v = price.get(k)
                if isinstance(v, (int, float)):
                    old = v
                    break
                if isinstance(v, dict):
                    nv = _num(v)
                    if isinstance(nv, (int, float)):
                        old = nv
                        break

    # 2) cur/old олдоогүй бол өнгө/хэмжээнээс агрегат гаргана
    if cur is None or old is None:
        colors = (detail or {}).get("colors") or []
        cur_candidates, old_candidates = [], []
        for c in colors:
            for sz in (c.get("sizes") or []):
                p = sz.get("price")
                # current
                if isinstance(p, (int, float)):
                    cur_candidates.append(p)
                elif isinstance(p, dict):
                    nv = _num(p)
                    if isinstance(nv, (int, float)):
                        cur_candidates.append(nv)
                # old (заримдаа dict дотор тусдаа талбаруудтай байдаг)
                if isinstance(p, dict):
                    for k in ("oldRetail", "previous", "original", "oldValue"):
                        v = p.get(k)
                        if isinstance(v, (int, float)):
                            old_candidates.append(v)
                            break
                        if isinstance(v, dict):
                            nv = _num(v)
                            if isinstance(nv, (int, float)):
                                old_candidates.append(nv)
                                break
        if cur is None and cur_candidates:
            cur = min(cur_candidates)  # хамгийн бага current
        if old is None and old_candidates:
            old = max(old_candidates)  # хамгийн их old

    # 3) cent -> CNY
    cur = round(cur / 100, 2) if isinstance(cur, (int, float)) else None
    old = round(old / 100, 2) if isinstance(old, (int, float)) else None
    return cur, old

def _images_from_color(color: dict) -> list[str]:
    out = []
    for media in (color.get("xmedia") or []):
        if isinstance(media, dict) and media.get("type") == "image":
            url = media.get("url")
            if isinstance(url, str) and url:
                if "{width}" in url:
                    url = url.replace("{width}", "1024")
                url = url.split("&w=")[0]
                out.append(url)
    pdp = color.get("pdpMedia") or {}
    url = pdp.get("url")
    if isinstance(url, str) and url:
        if "{width}" in url:
            url = url.replace("{width}", "1024")
        url = url.split("&w=")[0]
        out.append(url)

    # remove dups
    seen, uniq = set(), []
    for u in out:
        if u and u not in seen:
            seen.add(u)
            uniq.append(u)
    return uniq

def _sizes_from_color(color: dict) -> list[str]:
    sizes_info = []
    for size in (color.get("sizes") or []):
        nm = size.get("name")
        av = size.get("availability")
        if nm:
            sizes_info.append(f"{nm} ({av})" if av else nm)
    return sizes_info

def _merge_sizes_with_meta(colors_rows: list[dict], meta_list: list[dict]) -> None:
    """
    productMetaData[]-ийн (colorName, sizeName, availability) мэдээллийг
    Sizes Available талбарт давхар нэгтгэнэ.
    """
    if not meta_list:
        return
    meta_map = {}
    for m in meta_list:
        c = (m.get("colorName") or "").strip()
        s = (m.get("sizeName") or "").strip()
        av = (m.get("availability") or "").strip()
        if not c or not s:
            continue
        meta_map.setdefault(c, {})
        meta_map[c][s] = av

    for row in colors_rows:
        c = (row.get("Color") or "").strip()
        if c in meta_map:
            sizes = row.get("Sizes Available", "")
            sizes_set = set([s.strip() for s in sizes.split(";") if s.strip()])
            for s, av in meta_map[c].items():
                label = f"{s} ({av})" if av else s
                if label not in sizes_set:
                    sizes_set.add(label)
            row["Sizes Available"] = "; ".join(sorted(sizes_set))


# -------------------------- Category Fallback --------------------------
def _fallback_category_from_sheet(product_id: str | int, seo_id: str | None, product_list_df: pd.DataFrame) -> tuple[str | None, str | None]:
    """
    product_list sheet-ээс Product ID (discern) эсвэл SEO Product ID тааруулж
    Category ID/Name-ийг нөхөж буцаана.
    """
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


# -------------------------- Transform (PDP → rows) --------------------------
def process_product_details(json_data):
    if not isinstance(json_data, dict) or "product" not in json_data:
        return None

    product = json_data["product"]
    detail = product.get("detail") or {}
    seo = json_data.get("seo") or {}
    category_info = json_data.get("category") or {}

    product_id = product.get("id")
    product_name = product.get("name") or ""

    # Үнэ
    current_price, old_price = _extract_prices(product, detail)
    discount_percentage = None
    if isinstance(current_price, (int, float)) and isinstance(old_price, (int, float)) and old_price > current_price:
        discount_percentage = round((old_price - current_price) * 100.0 / old_price, 2)

    # Категори PDP-ээс
    category_id = category_info.get("id")
    category_name = category_info.get("name")

    # PDP-д байхгүй бол sheet-ээс нөхнө
    if not category_id or not category_name:
        seo_id = seo.get("seoProductId")
        global _PRODUCT_LIST_DF
        if _PRODUCT_LIST_DF is not None:
            fb_id, fb_name = _fallback_category_from_sheet(product_id, seo_id, _PRODUCT_LIST_DF)
            category_id = category_id or fb_id
            category_name = category_name or fb_name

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
            pct_str = f" {pct}" if pct is not None else ""
            composition_parts.append(f"{part_name}: {mat}{pct_str}")
    composition = "; ".join(composition_parts) if composition_parts else "N/A"

    rows = []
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
            sku = color.get("reference") or ""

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

    # productMetaData[]-аар хэмжээ баталгаажуулалт
    _merge_sizes_with_meta(rows, json_data.get("productMetaData") or [])

    return pd.DataFrame(rows) if rows else None


# -------------------------- Orchestrator --------------------------
def scrape_product_details(selected_products):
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

    upload_to_google_sheets(all_details, "product_detailed")
    return all_details


# -------------------------- Runner --------------------------
if __name__ == "__main__":
    # product_list-ийг fallback зориулалтаар глобалд ачаална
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
