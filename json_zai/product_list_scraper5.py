import pandas as pd
import requests
import time
import random
import re
import urllib.parse as urlparse
from google_sheets_integration import upload_to_google_sheets, read_sheet_as_df

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36",
]

PROXIES = []

# -------------------- Helpers --------------------
def get_random_user_agent():
    return random.choice(USER_AGENTS)


def get_random_proxy():
    if PROXIES:
        proxy = random.choice(PROXIES)
        return {"http": proxy, "https": proxy}
    return None


def create_product_slug(product_name):
    slug = (product_name or "").lower()
    slug = re.sub(r"\s+", "-", slug)
    slug = re.sub(r"[^a-z0-9-]", "", slug)
    slug = slug.strip("-")
    return slug


def extract_v1_from_category_link(link: str) -> str | None:
    """Extract v1 from a Category Link like .../woman-dresses-l1066.html?v1=2420896"""
    try:
        q = urlparse.urlsplit(str(link)).query
        params = dict(urlparse.parse_qsl(q))
        return params.get("v1")
    except Exception:
        return None


# -------------------- Fetch (multi-page support) --------------------

def _find_more_product_urls(obj) -> set:
    """Recursively find additional '/category/<id>/products?ajax=true' URLs in the JSON payload.
    Catches fields like 'next', 'loadMore', etc.
    """
    found = set()
    if isinstance(obj, dict):
        for v in obj.values():
            found |= _find_more_product_urls(v)
    elif isinstance(obj, list):
        for v in obj:
            found |= _find_more_product_urls(v)
    elif isinstance(obj, str):
        s = obj
        if "/category/" in s and "/products?ajax=true" in s:
            found.add(s)
    return found


def _merge_product_payloads(payloads: list[dict]) -> dict:
    base = {"productGroups": []}
    for p in payloads:
        try:
            groups = p.get("productGroups", [])
            if isinstance(groups, list):
                base["productGroups"].extend(groups)
        except Exception:
            pass
    return base


def fetch_products_for_category(category_id, retries=5, delay_between_retries=10):
    """Fetch *all* pages for a category by following any 'load more' URLs in the JSON.
    This helps when the first response is a subset (e.g., 11 of 22).
    """
    first_url = f"https://www.zara.cn/cn/en/category/{category_id}/products?ajax=true"
    queue = [first_url]
    seen = set()
    collected = []

    while queue:
        url = queue.pop(0)
        if url in seen:
            continue
        seen.add(url)

        for attempt in range(retries):
            user_agent = get_random_user_agent()
            proxy = get_random_proxy()
            headers = {
                "User-Agent": user_agent,
                "Accept": "application/json, text/plain, */*",
                "Referer": "https://www.zara.cn/",
            }
            try:
                resp = requests.get(url, headers=headers, proxies=proxy, timeout=20)
                resp.raise_for_status()
                data = resp.json()
                pg = data.get("productGroups", [])
                print(f"    · productGroups: {len(pg)} (url={url})")
                collected.append(data)

                # discover more pages/urls from this payload
                more_urls = _find_more_product_urls(data)
                normalized = set()
                for u in more_urls:
                    if u.startswith("http"):
                        normalized.add(u)
                    else:
                        normalized.add("https://www.zara.cn" + u)
                for u in normalized:
                    if u not in seen and u not in queue:
                        queue.append(u)
                break
            except Exception as e:
                print(f"Алдаа гарлаа (attempt {attempt + 1}/{retries}): {e}")
                if attempt < retries - 1:
                    time.sleep(delay_between_retries * (attempt + 1))
        else:
            print(f"  !! Алгаслаа: {url}")

        # safety cap to avoid infinite loops
        if len(seen) > 20:
            print("  !! Page cap reached (20). Stopping follow-up pages.")
            break

    if not collected:
        return None

    return _merge_product_payloads(collected)


# -------------------- Transform --------------------

def process_and_save_products(json_data, source_category_id, source_category_name):
    BASE_URL = "https://www.zara.cn/cn/en/"
    products_data = []
    if not isinstance(json_data, dict):
        return pd.DataFrame(products_data)

    for group in json_data.get("productGroups", []):
        for element in group.get("elements", []):
            for product in element.get("commercialComponents", []):
                product_id = product.get("id", "")
                name = product.get("name", "")
                description = product.get("description", "")

                current_price_raw = product.get("price")
                old_price_raw = product.get("oldPrice")
                current_price = f"{current_price_raw / 100:.2f}" if isinstance(current_price_raw, (int, float)) else ""
                old_price = f"{old_price_raw / 100:.2f}" if isinstance(old_price_raw, (int, float)) else ""

                xmedia_info = product.get("xmedia", [])
                image_url = ""
                if xmedia_info and isinstance(xmedia_info, list) and isinstance(xmedia_info[0], dict):
                    sources = xmedia_info[0].get("sources", [])
                    if sources and isinstance(sources, list) and isinstance(sources[0], dict):
                        image_url = sources[0].get("url", "")

                product_slug = create_product_slug(name)
                seo_product_id = (product.get("seo") or {}).get("seoProductId", "")
                product_url = f"{BASE_URL}{product_slug}-p{seo_product_id}.html"

                detail_info = product.get("detail", {}) or {}
                colors = detail_info.get("colors", []) or []

                if not colors:
                    products_data.append({
                        "Product ID": product_id,
                        "Product Name": name,
                        "Product URL": product_url,
                        "Description": description,
                        "Current Price (MNT)": current_price,  # NOTE: actually CNY; kept for compatibility
                        "Old Price (MNT)": old_price,          # NOTE: actually CNY
                        "Image URL": image_url,
                        "Source Category ID": source_category_id,
                        "Source Category Name": source_category_name,
                        "Color ID": "",
                        "Color Name": "",
                        "SKU Code": "",
                        "selected": False,
                    })
                else:
                    display_ref = detail_info.get("displayReference", "")
                    for color in colors:
                        color_id = color.get("id", "")
                        color_name = color.get("name", "")
                        sku_code = f"{display_ref}/{str(color_id)[-3:]}" if color_id else ""
                        products_data.append({
                            "Product ID": product_id,
                            "Product Name": name,
                            "Product URL": product_url,
                            "Description": description,
                            "Current Price (MNT)": current_price,  # NOTE: actually CNY
                            "Old Price (MNT)": old_price,          # NOTE: actually CNY
                            "Image URL": image_url,
                            "Source Category ID": source_category_id,
                            "Source Category Name": source_category_name,
                            "Color ID": color_id,
                            "Color Name": color_name,
                            "SKU Code": sku_code,
                            "selected": False,
                        })
    return pd.DataFrame(products_data)


def expand_to_descendant_categories(categories_df: pd.DataFrame, selected_df: pd.DataFrame) -> pd.DataFrame:
    """Given selected categories, include all descendants (by Full Path prefix)."""
    if "Full Path" not in categories_df.columns:
        return selected_df
    out_rows = []
    for _, row in selected_df.iterrows():
        sel_path = str(row.get("Full Path") or "").strip()
        if not sel_path:
            out_rows.append(row)
            continue
        mask = categories_df["Full Path"].astype(str).str.startswith(sel_path)
        out_rows.append(categories_df[mask])
    if not out_rows:
        return selected_df
    return pd.concat(out_rows, ignore_index=True).drop_duplicates(subset=["Category ID"], keep="first")


def build_selection(categories_df: pd.DataFrame) -> list[dict]:
    """Build a list of {id,name,seo_id,full_path} for selected categories + descendants."""
    # 1) normalize column names/spaces
    categories_df = categories_df.copy()
    categories_df.columns = categories_df.columns.str.strip()

    # 2) flexible boolean for selected
    sel_col = next((c for c in categories_df.columns if c.strip().lower() == "selected"), None)
    if sel_col is None:
        raise ValueError("Sheet-д 'selected' багана байхгүй байна.")

    selected_mask = (
        categories_df[sel_col]
        .astype(str)
        .str.strip()
        .str.lower()
        .isin(["true", "1", "yes", "y"])
    )
    selected_df = categories_df[selected_mask].copy()

    # 3) Fill missing Category ID from Category Link (?v1=...)
    if ("Category ID" not in selected_df.columns) or (selected_df["Category ID"].isna().all()):
        if "Category Link" in selected_df.columns:
            selected_df["Category ID"] = selected_df["Category Link"].apply(extract_v1_from_category_link)
        else:
            raise ValueError("Category ID эсвэл Category Link баганаас аль нэг нь заавал хэрэгтэй.")

    # 4) Auto-include descendants
    selected_plus_desc = expand_to_descendant_categories(categories_df, selected_df)

    # 5) Prepare records
    records = []
    for _, r in selected_plus_desc.iterrows():
        cid = str(r.get("Category ID", "")).strip()
        if not cid:
            continue
        records.append({
            "id": cid,
            "name": (r.get("Category Name") or ""),
            "seo_id": str((r.get("SEO ID") or "")).strip(),
            "full_path": (r.get("Full Path") or ""),
        })
    # Deduplicate by id
    seen = set()
    uniq = []
    for rec in records:
        if rec["id"] in seen:
            continue
        seen.add(rec["id"])
        uniq.append(rec)
    return uniq


# -------------------- Dedupe --------------------

def _normalize_view_all(name: str) -> bool:
    if not name:
        return False
    s = str(name).strip().upper()
    # Common variants / locales you might see; extend as needed
    return (
        "VIEW ALL" in s
        or s in {"ALL", "全部", "查看全部", "TÜÜM", "БҮГД"}
    )


def dedupe_products(df: pd.DataFrame, categories_df: pd.DataFrame, drop_all_view_all: bool = False) -> pd.DataFrame:
    if df.empty:
        return df

    # Map Source Category ID -> Level from categories sheet
    level_map = {}
    if isinstance(categories_df, pd.DataFrame) and not categories_df.empty:
        cols = {c.strip().lower(): c for c in categories_df.columns}
        cid_col = cols.get("category id")
        lvl_col = cols.get("level")
        if cid_col and lvl_col:
            try:
                tmp = categories_df[[cid_col, lvl_col]].copy()
                tmp.columns = ["Category ID", "Level"]
                # Ensure strings for join
                tmp["Category ID"] = tmp["Category ID"].astype(str).str.strip()
                level_map = dict(zip(tmp["Category ID"], tmp["Level"]))
            except Exception:
                level_map = {}

    df = df.copy()
    # Normalize types for mapping
    df["Source Category ID"] = df["Source Category ID"].astype(str).str.strip()
    df["__source_level__"] = df["Source Category ID"].map(level_map).fillna(0).astype(int)
    df["__is_view_all__"] = df["Source Category Name"].apply(_normalize_view_all)

    if drop_all_view_all:
        # Drop all "VIEW ALL" regardless of duplicates
        return df[~df["__is_view_all__"]].drop(columns=["__source_level__", "__is_view_all__"])

    # Priority: not view_all (1) vs view_all (0), then deeper level
    df["__priority__"] = (~df["__is_view_all__"]).astype(int) * 1000 + df["__source_level__"]

    # Handle missing Color ID by treating None as a separate value
    for col in ["Product ID", "Color ID"]:
        if col not in df.columns:
            df[col] = ""

    # Sort by priority desc, then stable tie-breaker by Source Category ID desc
    df = df.sort_values(by=["Product ID", "Color ID", "__priority__", "Source Category ID"],
                        ascending=[True, True, False, False])

    # Keep the best row per (Product ID, Color ID)
    df = df.drop_duplicates(subset=["Product ID", "Color ID"], keep="first")

    # Cleanup helper columns
    return df.drop(columns=["__source_level__", "__is_view_all__", "__priority__"], errors="ignore")


# -------------------- Enrichment (Parent + Full Path) --------------------

def _parent_from_full_path(full_path: str) -> str:
    parts = [p.strip() for p in str(full_path or "").split(">") if str(p).strip()]
    if len(parts) >= 2:
        return parts[-2]
    return ""


def enrich_products_with_category_path(products_df: pd.DataFrame, categories_df: pd.DataFrame) -> pd.DataFrame:
    """Add Parent Category and Full Path info based on Source Category ID."""
    if products_df.empty or categories_df is None or categories_df.empty:
        return products_df

    # Prepare categories subset for merge
    cat = categories_df.copy()
    cat.columns = cat.columns.str.strip()
    # Mapping: Category ID -> (Full Path, Category Name)
    need_cols = {}
    for col in cat.columns:
        low = col.strip().lower()
        if low == "category id":
            need_cols["Category ID"] = col
        elif low == "full path":
            need_cols["Full Path"] = col
        elif low == "category name":
            need_cols["Category Name"] = col
    keep = [need_cols.get("Category ID"), need_cols.get("Full Path"), need_cols.get("Category Name")]
    keep = [c for c in keep if c]
    if not keep or need_cols.get("Category ID") is None:
        return products_df

    cat = cat[keep].copy()
    cat.rename(columns={need_cols["Category ID"]: "Category ID",
                        need_cols.get("Full Path", "Full Path"): "Full Path",
                        need_cols.get("Category Name", "Category Name"): "Category Name"}, inplace=True)
    cat["Category ID"] = cat["Category ID"].astype(str).str.strip()

    df = products_df.copy()
    df["Source Category ID"] = df["Source Category ID"].astype(str).str.strip()

    merged = df.merge(cat, how="left", left_on="Source Category ID", right_on="Category ID", suffixes=("", "_cat"))
    merged["Parent Category Name"] = merged["Full Path"].apply(_parent_from_full_path)
    # Keep only one full path column named exactly 'Full Path' for clarity
    merged["Full Path"] = merged["Full Path"].fillna("")
    # Human-friendly combined label: Parent > Source
    merged["Source Category (Parent > Source)"] = merged.apply(
        lambda r: (f"{r['Parent Category Name']} > {r['Source Category Name']}") if r.get("Parent Category Name") else r["Source Category Name"],
        axis=1
    )
    # Drop helper duplicate id and any extra columns introduced by merge
    drop_cols = [c for c in ["Category ID", "Category Name", "Full Path_cat", "Category Name_cat", "Category Full Path"] if c in merged.columns]
    merged.drop(columns=drop_cols, inplace=True)
    return merged


# -------------------- Orchestration --------------------

def reorder_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Place Parent/Full Path right BEFORE Source Category ID/Name; keep other columns order stable."""
    if df.empty:
        return df
    preferred = [
        "Product ID","Product Name","Product URL","Description",
        "Current Price (MNT)","Old Price (MNT)","Image URL",
        # Inserted metadata
        "Parent Category Name","Full Path",
        # Then original source columns
        "Source Category ID","Source Category Name",
        # Rest
        "Color ID","Color Name","SKU Code","selected",
        "Source Category (Parent > Source)",
    ]
    cols = [c for c in preferred if c in df.columns]
    remaining = [c for c in df.columns if c not in cols]
    return df[cols + remaining]


def scrape_product_lists(selected_categories: list[dict]):
    all_products = pd.DataFrame()
    for rec in selected_categories:
        category_id = rec["id"]
        category_name = rec["name"]
        seo_id = rec.get("seo_id")

        print(f"Боловсруулж байна: {category_name} (ID: {category_id})")
        product_json_data = fetch_products_for_category(category_id)

        products_df = pd.DataFrame()
        if product_json_data:
            products_df = process_and_save_products(product_json_data, category_id, category_name)

        # Fallback: if 0 rows, try SEO ID (some pages map better by seo id)
        if products_df.empty and seo_id and seo_id != category_id:
            print(f"  - 0 бүтээгдэхүүн. SEO ID-р дахин оролдож байна: {seo_id}")
            product_json_data2 = fetch_products_for_category(seo_id)
            if product_json_data2:
                products_df = process_and_save_products(product_json_data2, seo_id, f"{category_name} (SEO)")

        if not products_df.empty:
            all_products = pd.concat([all_products, products_df], ignore_index=True)
            print(f"  - {len(products_df)} бүтээгдэхүүн нэмэгдлээ")
        else:
            print(f"  - Алдаа/хоосон: {category_name}")

        time.sleep(random.uniform(2, 5))

    # Always keep the raw list for inspection
    upload_to_google_sheets(all_products, "product_list")
    return all_products


if __name__ == "__main__":
    # Google Sheets-ээс category sheet-г уншина
    categories_df = read_sheet_as_df("category")

    selected_records = build_selection(categories_df)
    print(f"Сонгогдсон категори (өргөтгөсөн): {len(selected_records)}")
    for rec in selected_records[:5]:
        print(" -", rec["id"], rec["name"])

    if not selected_records:
        print("Сонгосон категори алга! Sheets дээр selected==True болгон тохируулна уу.")
    else:
        products = scrape_product_lists(selected_records)
        # De-duplicate: prefer specific categories over VIEW ALL
        categories_df = read_sheet_as_df("category")
        products_dedup = dedupe_products(products, categories_df, drop_all_view_all=False)
        # Enrich with parent and full path (keeps only one 'Full Path')
        products_final = enrich_products_with_category_path(products_dedup, categories_df)
        # Reorder columns as requested
        products_final = reorder_columns(products_final)
        # Upload both sheets: raw and dedup/enriched
        upload_to_google_sheets(products_final, "product_list_dedup")
        if not products_final.empty:
            print(f"Нийт {len(products_final)} бүтээгдэхүүн (давхардал арилгасан + parent/fullpath) амжилттай хадгаллаа")
