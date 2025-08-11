import gspread
from oauth2client.service_account import ServiceAccountCredentials
import pandas as pd

def upload_to_google_sheets(df, sheet_name):
    try:
        scope = [
            'https://spreadsheets.google.com/feeds',
            'https://www.googleapis.com/auth/drive'
        ]
        creds = ServiceAccountCredentials.from_json_keyfile_name('credentials.json', scope)
        client = gspread.authorize(creds)

        spreadsheet_title = "Zara Product Data"
        try:
            spreadsheet = client.open(spreadsheet_title)
        except gspread.SpreadsheetNotFound:
            spreadsheet = client.create(spreadsheet_title)

        try:
            worksheet = spreadsheet.worksheet(sheet_name)
        except gspread.WorksheetNotFound:
            worksheet = spreadsheet.add_worksheet(title=sheet_name, rows="100", cols="20")

        worksheet.clear()
        worksheet.update([df.columns.values.tolist()] + df.values.tolist())
        print(f"'{sheet_name}' амжилттай Google Sheets-д хадгалагдлаа")
        return True
    except Exception as e:
        print(f"Google Sheets-д хадгалахад алдаа гарлаа: {e}")
        return False

def read_sheet_as_df(sheet_name):
    """Google Sheets-ийн sheet-ийг pandas DataFrame болгон унших"""
    scope = [
        'https://spreadsheets.google.com/feeds',
        'https://www.googleapis.com/auth/drive'
    ]
    creds = ServiceAccountCredentials.from_json_keyfile_name('credentials.json', scope)
    client = gspread.authorize(creds)
    spreadsheet = client.open("Zara Product Data")
    worksheet = spreadsheet.worksheet(sheet_name)
    data = worksheet.get_all_records()
    return pd.DataFrame(data)
