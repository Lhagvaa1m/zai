from category_scraper import scrape_categories
from product_list_scraper import scrape_product_lists
from product_detail_scraper import scrape_product_details

def main():
    print("=== Zara Бүтээгдэхүүний Мэдээллийн Систем ===")
    
    # 1. Категориудыг татах
    print("\n1. Категориудыг татаж байна...")
    categories_df = scrape_categories()
    if categories_df is None or categories_df.empty:
        print("Категориуд татагдсангүй. Программыг зогсооно.")
        return
    
    # Хэрэглэгчээс категори сонгох
    print("\nСонгох категориудаа ID-гаар оруулна уу (жишээ нь: 12345,67890):")
    selected_category_ids = input().split(',')
    selected_categories = []
    
    for cat_id in selected_category_ids:
        cat_id = cat_id.strip()
        category_row = categories_df[categories_df['Category ID'] == int(cat_id)]
        if not category_row.empty:
            cat_name = category_row.iloc[0]['Category Name']
            selected_categories.append((int(cat_id), cat_name))
    
    if not selected_categories:
        print("Зөв категори ID оруулаагүй байна. Программыг зогсооно.")
        return
    
    # 2. Бүтээгдэхүүний жагсаалтыг татах
    print("\n2. Сонгосон категориудаас бүтээгдэхүүний жагсаалтыг татаж байна...")
    products_df = scrape_product_lists(selected_categories)
    if products_df.empty:
        print("Бүтээгдэхүүнүүд татагдсангүй. Программыг зогсооно.")
        return
    
    # Хэрэглэгчээс бүтээгдэхүүн сонгох
    print("\nСонгох бүтээгдэхүүнүүдээ ID-гаар оруулна уу (жишээ нь: 12345678,87654321):")
    selected_product_ids = input().split(',')
    selected_product_ids = [pid.strip() for pid in selected_product_ids]
    
    if not selected_product_ids:
        print("Зөв бүтээгдэхүүн ID оруулаагүй байна. Программыг зогсооно.")
        return
    
    # 3. Бүтээгдэхүүний дэлгэрэнгүй мэдээллийг татах
    print("\n3. Сонгосон бүтээгдэхүүнүүдийн дэлгэрэнгүй мэдээллийг татаж байна...")
    details_df = scrape_product_details(selected_product_ids)
    if details_df.empty:
        print("Бүтээгдэхүүний дэлгэрэнгүй мэдээлэл татагдсангүй.")
        return
    
    print("\n=== Бүх процесс амжилттай дууслаа ===")
    print("Google Sheets дэх 'Zara Product Data' файлд дараах sheet-үүд байна:")
    print("- category: Категорийн мэдээлэл")
    print("- product_list: Бүтээгдэхүүний жагсаалт")
    print("- product_detailed: Бүтээгдэхүүний дэлгэрэнгүй мэдээлэл")

if __name__ == "__main__":
    main()