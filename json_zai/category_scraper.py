import pandas as pd
import re
import requests
import numpy as np
from google_sheets_integration import upload_to_google_sheets

def generate_product_link(seo_keyword, seo_id):
    if seo_keyword and seo_id:
        cleaned_keyword = re.sub(r'[^a-zA-Z0-9-]', '', seo_keyword).lower()
        url_path = f"/cn/en/{cleaned_keyword}-l{seo_id}.html"
        return f"https://www.zara.cn{url_path}"
    return None

def extract_category_data(category, level=0, parent_path="", all_categories_data=None):
    if all_categories_data is None:
        all_categories_data = []

    current_path = f"{parent_path} > {category['name']}" if parent_path else category['name']
    
    category_id = category.get('id')
    category_name = category.get('name', 'N/A')
    section_name = category.get('sectionName', 'N/A')
    
    seo_info = category.get('seo', {})
    seo_id = seo_info.get('seoCategoryId')
    seo_keyword = seo_info.get('keyword')
    
    product_link = generate_product_link(seo_keyword, seo_id)

    row_data = {
        'Category ID': category_id,
        'Category Name': category_name,
        'Full Path': current_path,
        'Section Name': section_name,
        'Level': level - 1,
        'Layout': category.get('layout', 'N/A'),
        'Content Type': category.get('contentType', 'N/A'),
        'Redirected': category.get('isRedirected', False),
        'Key': category.get('key', 'N/A'),
        'SEO ID': seo_id,
        'SEO Keyword': seo_keyword,
        'Hidden In Menu': seo_info.get('isHiddenInMenu', False),
        'Must Display Content': category.get('attributes', {}).get('mustDisplayContent', False),
        'Show Subcategories': category.get('attributes', {}).get('showSubcategories', False),
        'Product Link': product_link
    }
    all_categories_data.append(row_data)

    for subcat in category.get('subcategories', []):
        extract_category_data(subcat, level + 1, current_path, all_categories_data)
    
    return all_categories_data

def scrape_categories():
    url = "https://www.zara.cn/cn/en/categories?ajax=true"
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36'
    }

    try:
        response = requests.get(url, headers=headers)
        response.raise_for_status()
        data = response.json()
    except Exception as e:
        print(f"Алдаа гарлаа: {e}")
        return None

    categories_data_list = []
    main_categories = data.get('categories', [])
    
    if main_categories:
        for main_category in main_categories:
            extract_category_data(main_category, level=0, parent_path="", all_categories_data=categories_data_list)
    else:
        print("Категорийн мэдээлэл олдсонгүй")
        return None

    df = pd.DataFrame(categories_data_list)
    
    # NaN, inf, -inf цэвэрлэх (Google Sheets-д бичихэд шаардлагатай)
    df = df.replace([np.inf, -np.inf], np.nan).fillna('')

    # "selected" гэсэн шинэ багана (анх бүх мөрүүд False)
    df["selected"] = False

    # Google Sheets-д хадгалах
    upload_to_google_sheets(df, "category")
    return df

if __name__ == "__main__":
    categories = scrape_categories()
    if categories is not None:
        print(f"Нийт {len(categories)} категори амжилттай Google Sheets-д хадгалагдлаа")
