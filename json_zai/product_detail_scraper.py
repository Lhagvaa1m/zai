import pandas as pd
import requests
import json
import re
import time
import random
from google_sheets_integration import upload_to_google_sheets

# User-Agent болон Proxy жагсаалтууд (product_list_scraper.py-тэй ижил)
USER_AGENTS = [ ... ]
PROXIES = [ ... ]

def get_random_user_agent():
    return random.choice(USER_AGENTS)

def get_random_proxy():
    if PROXIES:
        return {"http": random.choice(PROXIES), "https": random.choice(PROXIES)}
    return None

def clean_html(raw_html):
    """HTML тагуудыг арилгах"""
    if raw_html is None:
        return ""
    cleanr = re.compile('<.*?>')
    cleantext = re.sub(cleanr, '', raw_html)
    return cleantext.strip()

def fetch_product_details(product_id, retries=3):
    """Бүтээгдэхүүний дэлгэрэнгүй мэдээллийг татах"""
    product_url = f"https://www.zara.cn/cn/en/product-p{product_id}.html?ajax=true"
    
    for attempt in range(retries):
        user_agent = get_random_user_agent()
        proxy = get_random_proxy()
        headers = {'User-Agent': user_agent}
        
        try:
            response = requests.get(product_url, headers=headers, proxies=proxy, timeout=15)
            response.raise_for_status()
            return response.json()
        except Exception as e:
            print(f"Алдаа гарлаа (attempt {attempt + 1}/{retries}): {e}")
            if attempt < retries - 1:
                time.sleep(random.uniform(5, 10))
    
    return None

def process_product_details(json_data):
    """Бүтээгдэхүүний дэлгэрэнгүй мэдээллийг боловсруулах"""
    if not json_data or 'product' not in json_data:
        return None
    
    product = json_data['product']
    detail = product.get('detail', {})
    
    # Үндсэн мэдээлэл
    product_id = product.get('id')
    product_name = product.get('name')
    category_id = json_data.get('category', {}).get('id')
    category_name = json_data.get('category', {}).get('name')
    
    # Үнийн мэдээлэл
    price_info = product.get('price', {})
    current_price = price_info.get('currentRetail')
    old_price = price_info.get('oldRetail')
    
    # Хямдрал
    discount_percentage = None
    if current_price and old_price and old_price > current_price:
        discount_percentage = round(((old_price - current_price) / old_price) * 100, 2)
    
    # Тайлбар
    description = clean_html(detail.get('description') or detail.get('rawDescription') or 
                           json_data.get("seo", {}).get("description") or "N/A")
    
    # Найрлага
    composition_parts = []
    for part in detail.get("detailedComposition", {}).get("parts", []):
        part_name = part.get("description", "Unknown Part")
        for comp in part.get("components", []):
            mat = comp.get("material", "Unknown")
            pct = comp.get("percentage", "N/A")
            composition_parts.append(f"{part_name}: {mat} {pct}")
    
    composition = "; ".join(composition_parts) if composition_parts else "N/A"
    
    # Өнгөний хувилбарууд
    colors_data = []
    if 'colors' in detail:
        for color in detail['colors']:
            color_name = color.get('name')
            color_hex = color.get('hexCode')
            color_id = color.get('id')
            
            # Зургууд
            images = []
            if 'xmedia' in color:
                for media in color['xmedia']:
                    if media.get('type') == 'image' and 'url' in media:
                        img_url = media['url'].split('&w=')[0] if '{width}' in media['url'] else media['url']
                        images.append(img_url)
            
            # Хэмжээний мэдээлэл
            sizes_info = []
            for size in color.get('sizes', []):
                size_name = size.get('name')
                availability = size.get('availability')
                if size_name and availability:
                    sizes_info.append(f"{size_name} ({availability})")
            
            # SKU үүсгэх
            display_reference = detail.get('displayReference')
            sku = f"{display_reference}/{color_id}" if display_reference and color_id else color.get('reference')
            
            colors_data.append({
                'Product ID': product_id,
                'Product Name': product_name,
                'Category ID': category_id,
                'Category Name': category_name,
                'Color': color_name,
                'Color Hex Code': color_hex,
                'SKU': sku,
                'Sizes Available': "; ".join(sizes_info),
                'Images URL': ", ".join(images),
                'Current Price': current_price,
                'Old Price': old_price,
                'Discount Percentage': discount_percentage,
                'Description': description,
                'Composition': composition
            })
    
    return pd.DataFrame(colors_data)

def scrape_product_details(selected_products):
    """Сонгосон бүтээгдэхүүнүүдийн дэлгэрэнгүй мэдээллийг татах"""
    all_details = pd.DataFrame()
    
    for product_id in selected_products:
        print(f"Боловсруулж байна: Product ID {product_id}")
        
        product_json = fetch_product_details(product_id)
        if product_json:
            details_df = process_product_details(product_json)
            if details_df is not None and not details_df.empty:
                all_details = pd.concat([all_details, details_df], ignore_index=True)
                print(f"  - {len(details_df)} өнгөний хувилбар нэмэгдлээ")
            else:
                print(f"  - Мэдээлэл боловсруулахад алдаа гарлаа")
        else:
            print(f"  - Алдаа гарлаа: Product ID {product_id}")
        
        # Дараагийн хүсэлтээс өмнө хүлээх
        time.sleep(random.uniform(3, 7))
    
    # Google Sheets-д хадгалах
    upload_to_google_sheets(all_details, "product_detailed")
    return all_details

if __name__ == "__main__":
    # Жишээ: сонгосон бүтээгдэхүүнүүд
    selected_products = ["12345678", "87654321"]
    details = scrape_product_details(selected_products)
    if not details.empty:
        print(f"Нийт {len(details)} бүтээгдэхүүний дэлгэрэнгүй мэдээлэл амжилттай татагдлаа")