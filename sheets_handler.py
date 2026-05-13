"""
sheets_handler.py — Google Sheets 連携モジュール

【シート構成】
    シート名: "ヤフオク"
    列: A=取得日時 / B=キーワード / C=商品名 / D=価格 / E=残り時間 / F=入札数 / G=URL
"""

import os
from datetime import datetime
import gspread
from google.oauth2.service_account import Credentials

SHEET_ID   = os.getenv("GOOGLE_SHEET_ID", "")
CRED_PATH  = os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "./credentials.json")
SHEET_NAME = "ヤフオク"
SCOPES     = ["https://www.googleapis.com/auth/spreadsheets"]
COLUMNS    = ["取得日時", "キーワード", "商品名", "価格", "残り時間", "入札数", "URL"]


def _is_ready() -> bool:
    return bool(SHEET_ID) and os.path.exists(CRED_PATH)


def _get_worksheet():
    """認証してワークシートを返す。シートがなければ自動作成。"""
    creds  = Credentials.from_service_account_file(CRED_PATH, scopes=SCOPES)
    client = gspread.authorize(creds)
    ss     = client.open_by_key(SHEET_ID)
    try:
        ws = ss.worksheet(SHEET_NAME)
    except gspread.WorksheetNotFound:
        ws = ss.add_worksheet(title=SHEET_NAME, rows=5000, cols=len(COLUMNS))
        ws.append_row(COLUMNS, value_input_option="RAW")
    return ws


def save_yahuoku_items(keyword: str, items: list) -> tuple:
    """
    スクレイピング結果をスプレッドシートに追記。
    Returns: (保存件数, error_or_None)
    """
    if not _is_ready():
        return 0, "GOOGLE_SHEET_ID または credentials.json が未設定です"
    if not items:
        return 0, None

    try:
        ws  = _get_worksheet()
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        rows = [
            [now, keyword,
             item["name"], item["price"],
             item["deadline"], item["bids"], item["url"]]
            for item in items
        ]
        ws.append_rows(rows, value_input_option="RAW")
        return len(rows), None
    except Exception as e:
        return 0, f"シート書き込みエラー: {e}"


def get_yahuoku_items(keyword: str = "", limit: int = 100) -> tuple:
    """
    スプレッドシートからヤフオクデータを取得。
    Returns: (items, error_or_None)
    """
    if not _is_ready():
        return [], "GOOGLE_SHEET_ID または credentials.json が未設定です"

    try:
        ws       = _get_worksheet()
        all_rows = ws.get_all_records()  # ヘッダー行を自動除外した辞書リスト

        if keyword:
            all_rows = [r for r in all_rows if keyword in str(r.get("キーワード", ""))]

        all_rows.reverse()  # 新着順

        items = [
            {
                "name":     str(r.get("商品名", "")),
                "price":    int(r.get("価格", 0) or 0),
                "deadline": str(r.get("残り時間", "")),
                "bids":     str(r.get("入札数", "-")),
                "url":      str(r.get("URL", "")),
                "saved_at": str(r.get("取得日時", "")),
                "keyword":  str(r.get("キーワード", "")),
            }
            for r in all_rows[:limit]
        ]
        return items, None
    except Exception as e:
        return [], f"シート読み込みエラー: {e}"
