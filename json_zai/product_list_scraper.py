import pandas as pd
import requests
import time
import random
import re
from google_sheets_integration import upload_to_google_sheets, read_sheet_as_df

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36",
]

PROXIES = []

def get_random_user_agent():
    return random.choice(USER_AGENTS)

def get_random_proxy():
    if PROXIES:
        return {"http": random.choice(PROXIES), "https": random.choice(PROXIES)}
    return None

def create_product_slug(product_name):
    slug = product_name.lower()
    slug = re.sub(r'\s+', '-', slug)
    slug = re.sub(r'[^a-z0-9-]', '', slug)
    slug = slug.strip('-')
    return slug

def fetch_products_for_category(category_id, retries=5, delay_between_retries=10):
    category_product_url = f"https://www.zara.cn/cn/en/category/{category_id}/products?ajax=true"
    for attempt in range(retries):
        user_agent = get_random_user_agent()
        proxy = get_random_proxy()
        headers = {'User-Agent': user_agent}
        try:
            response = requests.get(category_product_url, headers=headers, proxies=proxy, timeout=15)
            response.raise_for_status()
            return response.json()
        except Exception as e:
            print(f"Алдаа гарлаа (attempt {attempt + 1}/{retries}): {e}")
            if attempt < retries - 1:
                time.sleep(delay_between_retries * (attempt + 1))
    return None

def process_and_save_products(json_data, source_category_id, source_category_name):
    BASE_URL = "https://www.zara.cn/cn/en/"
    products_data = []
    if 'productGroups' in json_data:
        for group in json_data['productGroups']:
            if 'elements' in group:
                for element in group['elements']:
                    if 'commercialComponents' in element:
                        for product in element['commercialComponents']:
                            product_id = product.get('id', '')
                            name = product.get('name', '')
                            description = product.get('description', '')
                            current_price_raw = product.get('price')
                            old_price_raw = product.get('oldPrice')
                            current_price = f"{current_price_raw / 100:.2f}" if isinstance(current_price_raw, (int, float)) else ''
                            old_price = f"{old_price_raw / 100:.2f}" if isinstance(old_price_raw, (int, float)) else ''
                            xmedia_info = product.get('xmedia', [])
                            image_url = ''
                            if xmedia_info and 'sources' in xmedia_info[0]:
                                image_url = xmedia_info[0]['sources'][0].get('url', '')
                            product_slug = create_product_slug(name)
                            seo_product_id = product.get('seo', {}).get('seoProductId', '')
                            product_url = f"{BASE_URL}{product_slug}-p{seo_product_id}.html"
                            detail_info = product.get('detail', {})
                            colors = detail_info.get('colors', [])
                            if not colors:
                                products_data.append({
                                    'Product ID': product_id,
                                    'Product Name': name,
                                    'Product URL': product_url,
                                    'Description': description,
                                    'Current Price (MNT)': current_price,
                                    'Old Price (MNT)': old_price,
                                    'Image URL': image_url,
                                    'Source Category ID': source_category_id,
                                    'Source Category Name': source_category_name,
                                    'Color ID': '',
                                    'Color Name': '',
                                    'SKU Code': ''
                                })
                            else:
                                for color in colors:
                                    color_id = color.get('id', '')
                                    color_name = color.get('name', '')
                                    sku_code = f"{detail_info.get('displayReference', '')}/{str(color_id)[-3:]}" if color_id else ''
                                    products_data.append({
                                        'Product ID': product_id,
                                        'Product Name': name,
                                        'Product URL': product_url,
                                        'Description': description,
                                        'Current Price (MNT)': current_price,
                                        'Old Price (MNT)': old_price,
                                        'Image URL': image_url,
                                        'Source Category ID': source_category_id,
                                        'Source Category Name': source_category_name,
                                        'Color ID': color_id,
                                        'Color Name': color_name,
                                        'SKU Code': sku_code
                                    })
    return pd.DataFrame(products_data)

def scrape_product_lists(selected_categories):
    all_products = pd.DataFrame()
    for category_id, category_name in selected_categories:
        print(f"Боловсруулж байна: {category_name} (ID: {category_id})")
        product_json_data = fetch_products_for_category(category_id)
        if product_json_data:
            products_df = process_and_save_products(product_json_data, category_id, category_name)
            all_products = pd.concat([all_products, products_df], ignore_index=True)
            print(f"  - {len(products_df)} бүтээгдэхүүн нэмэгдлээ")
        else:
            print(f"  - Алдаа гарлаа: {category_name}")
        time.sleep(random.uniform(2, 5))
    upload_to_google_sheets(all_products, "product_list")
    return all_products

if __name__ == "__main__":
    # Google Sheets-ээс category sheet-г уншина
    categories_df = read_sheet_as_df("category")
    selected_df = categories_df[categories_df['selected'] == True]
    selected_categories = list(zip(selected_df['Category ID'], selected_df['Category Name']))

    if not selected_categories:
        print("Сонгосон категори алга! Sheets дээр selected==True болгон тохируулна уу.")
    else:
        products = scrape_product_lists(selected_categories)
        if not products.empty:
            print(f"Нийт {len(products)} бүтээгдэхүүн амжилттай татагдлаа")
