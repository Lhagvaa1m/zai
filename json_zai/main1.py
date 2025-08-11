from category_scraper import scrape_categories
from product_list_scraper import scrape_product_lists
from google_sheets_integration import read_sheet_as_df

def main():
    print("\n--- 1-р алхам: Категори татаж Google Sheets-д хадгална ---")
    categories = scrape_categories()
    if categories is None:
        print("Категори татахад алдаа гарлаа!")
        return
    print("Категорийн таталт дууслаа.")
    print("Одоо Google Sheets-ээ (category sheet) нээгээд, 'selected' багана дээр TRUE гэж сонгоно уу.")
    input("\n==> Сонголтоо хийж дууссан бол Enter дарна уу...")

    print("\n--- 2-р алхам: Сонгогдсон категориудад харгалзах бараа татна ---")
    categories_df = read_sheet_as_df("category")
    print(categories_df['selected'].unique())  # Debug
    print(categories_df.head())                # Debug

    # Шинэ шүүлт: бүх утгыг string болгоод .upper() == "TRUE" гэж харна
    selected_df = categories_df[categories_df['selected'].astype(str).str.upper() == "TRUE"]
    selected_categories = list(zip(selected_df['Category ID'], selected_df['Category Name']))

    if not selected_categories:
        print("Сонгосон категори алга! Sheets дээр selected==TRUE болгон тохируулна уу.")
    else:
        print(f"{len(selected_categories)} категори сонгогдсон байна. Барааны таталт эхэлж байна...")
        products = scrape_product_lists(selected_categories)
        if not products.empty:
            print(f"Нийт {len(products)} бүтээгдэхүүн татагдлаа.")
        else:
            print("Бүтээгдэхүүн татахад алдаа гарлаа.")

if __name__ == "__main__":
    main()
