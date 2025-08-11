
import re
import requests
import pandas as pd
import numpy as np

try:
    from google_sheets_integration import upload_to_google_sheets
    _GS_AVAILABLE = True
except Exception:
    _GS_AVAILABLE = False

ZARA_CATEGORIES_URL = "https://www.zara.cn/cn/en/categories?ajax=true"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

DROP_TOKENS = {"sale"}
BASE_PREFIX = "https://www.zara.cn/cn/en"

def _clean_keyword(seo_keyword: str) -> str | None:
    if not seo_keyword:
        return None
    kw = re.sub(r"[^a-zA-Z0-9-]", "", str(seo_keyword)).lower()
    parts = [p for p in kw.split("-") if p]
    parts = [p for p in parts if p not in DROP_TOKENS]
    if not parts:
        return None
    return "-".join(parts)

def generate_category_link(seo_keyword: str, seo_id: int | str, v1: int | str | None) -> str | None:
    """
    Build category URL:
      https://www.zara.cn/cn/en/<seo-keyword>-l<seo-id>.html[?v1=<v1>]

    - Keep '?v1=' when v1 is provided (requested behavior)
    - Remove campaign tokens like '-sale' from keyword
    - Do NOT force 's-' prefix
    """
    if not (seo_keyword and seo_id):
        return None
    cleaned = _clean_keyword(seo_keyword)
    if not cleaned:
        return None
    url = f"{BASE_PREFIX}/{cleaned}-l{seo_id}.html"
    if v1 is not None and str(v1).strip() != "":
        url = f"{url}?v1={v1}"
    return url

def _extract_category_rows(category: dict, level: int, parent_path: str, rows: list):
    name = category.get("name", "N/A")
    current_path = f"{parent_path} > {name}" if parent_path else name

    seo_info = category.get("seo", {}) or {}
    seo_id = seo_info.get("seoCategoryId")
    seo_keyword = seo_info.get("keyword")

    # Per user: use Category ID as v1 (they observed v1 equals the category id in their dataset)
    v1_value = category.get("id")

    rows.append({
        "Category ID": category.get("id"),
        "Category Name": name,
        "Full Path": current_path,
        "Section Name": category.get("sectionName", "N/A"),
        "Level": level,
        'Layout': category.get('layout', 'N/A'),
        'Content Type': category.get('contentType', 'N/A'),
        'Redirected': category.get('isRedirected', False),
        'Key': category.get('key', 'N/A'),
        "SEO ID": seo_id,
        "SEO Keyword": seo_keyword,
        'Hidden In Menu': seo_info.get('isHiddenInMenu', False),
        'Must Display Content': category.get('attributes', {}).get('mustDisplayContent', False),
        'Show Subcategories': category.get('attributes', {}).get('showSubcategories', False),
        "Category Link": generate_category_link(seo_keyword, seo_id, v1_value),
        "selected": False,
    })

    for subcat in category.get("subcategories", []) or []:
        _extract_category_rows(subcat, level + 1, current_path, rows)

def scrape_categories(return_df: bool = True, write_to_sheets: bool = True, sheet_name: str = "category"):
    headers = {"User-Agent": USER_AGENT}
    resp = requests.get(ZARA_CATEGORIES_URL, headers=headers, timeout=30)
    resp.raise_for_status()
    data = resp.json()

    categories = data.get("categories", []) or []
    rows: list[dict] = []
    for root in categories:
        _extract_category_rows(root, level=0, parent_path="", rows=rows)

    df = pd.DataFrame(rows)
    df = df.replace([np.inf, -np.inf], np.nan).fillna("")

    if write_to_sheets and _GS_AVAILABLE:
        try:
            upload_to_google_sheets(df, sheet_name)
        except Exception as e:
            print(f"[WARN] Google Sheets upload failed: {e}")

    if return_df:
        return df

if __name__ == "__main__":
    try:
        out = scrape_categories(return_df=True, write_to_sheets=True, sheet_name="category")
        print(f"OK: {len(out)} categories processed.")
    except Exception as e:
        print(f"ERROR: {e}")
