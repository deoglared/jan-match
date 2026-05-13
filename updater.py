"""
updater.py — バックグラウンドDB一括更新 v4
  - JAN必須・利益ゼロ以下はDB保存スキップ
  - 包括的ノイズ正規表現フィルタ
  - Amazon価格はKeepa APIのみ（スクレイピング廃止）
  - 価格比4倍超はJANコード不一致として除外
"""
import os
import re
import time
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from scraper  import scrape_yahuoku
from database import init_db, upsert_product

# ── 状態管理 ─────────────────────────────────────────────────
_lock      = threading.Lock()
_status    = {"running": False, "progress": 0, "total": 0,
              "current_kw": "", "last_run": None, "error": None}
_stop_flag = threading.Event()

# ── 包括的ノイズ正規表現（中古・訳あり・ジャンク等を徹底排除）───
_NOISE_RE = re.compile(
    r'中古|ユーズド|used\b|ジャンク|junk\b|訳あり|訳有|難あり|難有|'
    r'傷あり|傷有|使用済|使用品|美品|良品|準新品|二手|故障|'
    r'破損|汚れ|動作未確認|部品取|パーツ取|修理|補修|不良|欠品|'
    r'箱なし|外箱なし|アウトレット|開封済|開封品|展示品|返品|'
    r'説明書なし|保証なし|ノークレーム|ノーリターン|現状渡|現状品',
    re.IGNORECASE,
)

# ── カテゴリマッピング ─────────────────────────────────────
_CATEGORY_MAP = {
    # ゲーム・ホビー
    "Nintendo Switch": "ゲーム・ホビー", "Nintendo Switch 2": "ゲーム・ホビー",
    "プレイステーション5": "ゲーム・ホビー", "Xbox": "ゲーム・ホビー",
    "Xbox Series X": "ゲーム・ホビー",
    "ポケモンカード": "ゲーム・ホビー", "遊戯王カード": "ゲーム・ホビー",
    "ワンピースカード": "ゲーム・ホビー", "ドラゴンボールカード": "ゲーム・ホビー",
    "MTGカード": "ゲーム・ホビー", "バトルスピリッツ": "ゲーム・ホビー",
    "レゴ": "ゲーム・ホビー", "プラモデル": "ゲーム・ホビー",
    "ガンプラ": "ゲーム・ホビー", "HGUC": "ゲーム・ホビー",
    "RG ガンプラ": "ゲーム・ホビー", "MG ガンプラ": "ゲーム・ホビー",
    "フィギュア": "ゲーム・ホビー", "アミーボ": "ゲーム・ホビー",
    "ボードゲーム": "ゲーム・ホビー", "ラジコン": "ゲーム・ホビー",
    "ドローン": "ゲーム・ホビー", "PS5コントローラー": "ゲーム・ホビー",
    "Joy-Con": "ゲーム・ホビー", "ねんどろいど": "ゲーム・ホビー",
    "figma フィギュア": "ゲーム・ホビー", "フィギュアーツ": "ゲーム・ホビー",
    "ポップアップパレード": "ゲーム・ホビー", "超合金": "ゲーム・ホビー",
    # カメラ・家電
    "カメラ": "カメラ・家電", "デジタル一眼": "カメラ・家電",
    "ミラーレスカメラ": "カメラ・家電", "ビデオカメラ": "カメラ・家電",
    "レンズ": "カメラ・家電", "三脚": "カメラ・家電",
    "Bluetooth スピーカー": "カメラ・家電", "ワイヤレスイヤホン": "カメラ・家電",
    "スマートウォッチ": "カメラ・家電", "タブレット": "カメラ・家電",
    "ゲーミングマウス": "カメラ・家電", "ゲーミングキーボード": "カメラ・家電",
    "モニター": "カメラ・家電", "Webカメラ": "カメラ・家電",
    "ルーター": "カメラ・家電", "SSD": "カメラ・家電",
    "ヘッドセット": "カメラ・家電", "プロジェクター": "カメラ・家電",
    "掃除ロボット": "カメラ・家電", "電気シェーバー": "カメラ・家電",
    "AirPods Pro": "カメラ・家電", "Apple Watch": "カメラ・家電",
    "iPad": "カメラ・家電", "Kindle": "カメラ・家電", "Galaxy Tab": "カメラ・家電",
    "外付けSSD": "カメラ・家電", "NVMe SSD": "カメラ・家電",
    "4Kモニター": "カメラ・家電", "ゲーミングヘッドセット": "カメラ・家電",
    "ソニー カメラ": "カメラ・家電", "キヤノン カメラ": "カメラ・家電",
    "ニコン カメラ": "カメラ・家電", "ソニー レンズ": "カメラ・家電",
    "キヤノン レンズ": "カメラ・家電",
    "ノイズキャンセリングイヤホン": "カメラ・家電",
    "スマートスピーカー": "カメラ・家電", "アクションカメラ": "カメラ・家電",
    # ファッション
    "ブランド財布": "ファッション", "腕時計": "ファッション",
    "ブランドバッグ": "ファッション", "スニーカー": "ファッション",
    "ブランドサングラス": "ファッション", "ベルト": "ファッション",
    "ナイキ スニーカー": "ファッション", "アディダス スニーカー": "ファッション",
    "ニューバランス スニーカー": "ファッション", "コンバース スニーカー": "ファッション",
    "バンズ スニーカー": "ファッション",
    "セイコー 腕時計": "ファッション", "カシオ 腕時計": "ファッション",
    "シチズン 腕時計": "ファッション",
    "ノースフェイス リュック": "ファッション", "ポーター バッグ": "ファッション",
    # アウトドア
    "キャンプ用品": "アウトドア", "テント": "アウトドア",
    "登山用品": "アウトドア", "釣り具": "アウトドア",
    "ゴルフクラブ": "アウトドア", "自転車": "アウトドア",
    "サーフボード": "アウトドア", "スキー板": "アウトドア",
    "スノーボード": "アウトドア",
    "バーベキューグリル": "アウトドア", "キャンプ ランタン": "アウトドア",
    "寝袋": "アウトドア", "クーラーボックス": "アウトドア",
    "アウトドアチェア": "アウトドア",
    "釣り竿": "アウトドア", "リール": "アウトドア",
    "ゴルフドライバー": "アウトドア", "ゴルフアイアン": "アウトドア",
    "ロードバイク": "アウトドア", "マウンテンバイク": "アウトドア",
    "テニスラケット": "アウトドア", "トレッキングポール": "アウトドア",
    # 日用品・その他
    "電動工具": "日用品・その他", "ミシン": "日用品・その他",
    "ホットプレート": "日用品・その他", "空気清浄機": "日用品・その他",
    "加湿器": "日用品・その他", "コーヒーメーカー": "日用品・その他",
    "炊飯器": "日用品・その他", "電気圧力鍋": "日用品・その他",
    "ドライヤー": "日用品・その他", "ヘアアイロン": "日用品・その他",
    "電動歯ブラシ": "日用品・その他", "体重計": "日用品・その他",
    "血圧計": "日用品・その他", "ヨガマット": "日用品・その他",
    "ダンベル": "日用品・その他",
    "フードプロセッサー": "日用品・その他", "電気ケトル": "日用品・その他",
    "トースター": "日用品・その他",
    "ダイソン 掃除機": "日用品・その他", "コードレス掃除機": "日用品・その他",
    "布団乾燥機": "日用品・その他",
    "バルミューダ トースター": "日用品・その他",
    "シャープ 空気清浄機": "日用品・その他",
}


def get_update_status() -> dict:
    with _lock:
        return dict(_status)


def request_stop():
    _stop_flag.set()


def _is_noise(name: str) -> bool:
    return bool(_NOISE_RE.search(name))


def _parse_hours(deadline: str) -> float:
    h = 0.0
    m = re.search(r'(\d+)\s*日',   deadline or ""); h += int(m.group(1)) * 24 if m else 0
    m = re.search(r'(\d+)\s*時間', deadline or ""); h += int(m.group(1))      if m else 0
    m = re.search(r'(\d+)\s*分',   deadline or ""); h += int(m.group(1)) / 60 if m else 0
    return h


def _jaccard(a: str, b: str) -> float:
    ta = set(re.findall(r'[A-Z0-9゠-ヿ一-鿿]+', a.upper()))
    tb = set(re.findall(r'[A-Z0-9゠-ヿ一-鿿]+', b.upper()))
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def _best_yafuoku(name: str, items: list):
    """ヤフオク新品リストから最適1件を選択（12時間未満・ノイズを除外）"""
    valid = []
    for y in items:
        if _parse_hours(y.get("deadline", "")) < 12:
            continue
        if _is_noise(y.get("name", "")):
            continue
        sim = _jaccard(name, y.get("name", ""))
        if sim < 0.15:
            continue
        valid.append({**y, "sim": sim})
    if not valid:
        return None
    best  = max(valid, key=lambda x: x["sim"] * 5 + (int(x.get("bids") or 0)))
    price = best.get("buynow") or best.get("price")
    return {"price": price, "url": best.get("url", ""), "deadline": best.get("deadline", "")}


def _calc_profit(amazon_price, rakuten_price, yahoo_price, yafuoku_price):
    """推定利益 = Amazon売価×0.9 − 最安仕入れ − 送料600円"""
    if not amazon_price:
        return None
    candidates = [p for p in [rakuten_price, yahoo_price, yafuoku_price] if p and p > 0]
    if not candidates:
        return None
    return int(amazon_price * 0.9 - min(candidates) - 600)


# ── 1ペアの処理 ──────────────────────────────────────────────
def _process_pair(kw: str, r_item, y_item, matched: bool,
                  keepa_cache: dict = None) -> None:
    from app import build_comparison
    comp = build_comparison(kw, r_item, y_item, matched)
    if not comp:
        return

    jan  = comp.get("jan", "")
    name = comp.get("name", "")

    # ① JANなし → 品質基準未達のため保存しない
    if not jan:
        return
    # ② ノイズタイトル → 保存しない
    if _is_noise(name):
        return

    # Amazon価格: Keepa APIのみ（スクレイピング廃止）
    kd = (keepa_cache or {}).get(jan, {})
    ap = kd.get("amazon_price") if kd else None

    # Keepaで価格が取れない場合はスキップ（品質保証のため）
    if not ap:
        return

    # Keepa由来の補完データ
    if not comp.get("image") and kd.get("image"):
        comp["image"] = kd["image"]
    if kd.get("asin"):
        asin = kd["asin"]
        base = f"https://www.amazon.co.jp/dp/{asin}"
        comp["amazon_url"] = (f"{base}?tag={os.getenv('AMAZON_ASSOCIATE_ID','')}"
                              if os.getenv("AMAZON_ASSOCIATE_ID") else base)

    yitems, _ = scrape_yahuoku(name, 30)

    ydata = _best_yafuoku(name, yitems)
    r = comp.get("rakuten") or {}
    y = comp.get("yahoo")   or {}

    # ③ 価格比バリデーション: 仕入れ候補のうち最安値を確認
    buy_prices = [p for p in [r.get("price"), y.get("price"),
                               ydata["price"] if ydata else None]
                  if p and p > 0]
    if not buy_prices:
        return
    min_buy = min(buy_prices)

    # Amazon価格が最安仕入れの4倍超 → JANコード不一致の可能性が高いためスキップ
    if ap > min_buy * 4:
        return

    # ④ 推定利益を事前計算
    profit = _calc_profit(ap, r.get("price"), y.get("price"),
                          ydata["price"] if ydata else None)

    # ⑤ 利益ゼロ以下 or 利益計算不能 → 保存しない
    if profit is None or profit <= 0:
        return

    upsert_product({
        "jan_code":            jan,
        "product_name":        name,
        "category":            _CATEGORY_MAP.get(kw, "その他"),
        "amazon_price":        ap,
        "rakuten_price":       r.get("price"),
        "rakuten_url":         r.get("url", ""),
        "yahoo_price":         y.get("price"),
        "yahoo_url":           y.get("url", ""),
        "yafuoku_price":       ydata["price"]    if ydata else None,
        "yafuoku_url":         ydata["url"]      if ydata else "",
        "yafuoku_end_time":    ydata["deadline"] if ydata else "",
        "amazon_url":          comp.get("amazon_url", ""),
        "keepa_url":           comp.get("keepa_url", ""),
        "aucfan_url":          comp.get("aucfan_url", ""),
        "image_url":           comp.get("image") or "",
        "keyword":             kw,
        "estimated_profit":    profit,
        "sales_rank_drops_30": kd.get("sales_rank_drops_30"),
        "amazon_in_stock":     kd.get("amazon_in_stock"),
        "matched":             matched,
    })


# ── 1キーワードの処理（Yahoo JAN起点フロー）────────────────────
def _update_one_keyword(kw: str) -> None:
    """
    Yahoo JAN起点フロー:
      1. Yahoo検索 → JAN取得
      2. Keepa 一括検索
      3. 楽天 JAN直接検索（上位15件を並列）
      4. 利益プラスのみDB保存
    """
    from app import search_yahoo, search_rakuten_by_jan, keepa_lookup_by_jan
    from app import amazon_search_url, keepa_url, aucfan_url, AMAZON_ASSOCIATE_ID

    y_items, _ = search_yahoo(kw, deep=True)  # バックグラウンド更新は10リクエスト/最大1,000件

    # JAN別最安値（ノイズ除外）
    yahoo_by_jan = {}
    for item in (y_items or []):
        jan = item.get("jan", "")
        if not jan or _is_noise(item.get("name", "")):
            continue
        if jan not in yahoo_by_jan or item["price"] < yahoo_by_jan[jan]["price"]:
            yahoo_by_jan[jan] = item

    if not yahoo_by_jan:
        return

    # Keepa 一括
    keepa_cache = keepa_lookup_by_jan(list(yahoo_by_jan.keys()))

    # 利益ポテンシャル上位15件を楽天JAN検索（並列）
    jans_with_ap = [
        j for j in yahoo_by_jan
        if keepa_cache.get(j, {}).get("amazon_price")
    ]
    jans_with_ap.sort(
        key=lambda j: keepa_cache[j]["amazon_price"] / yahoo_by_jan[j]["price"],
        reverse=True,
    )
    jans_to_lookup = jans_with_ap[:15]

    rakuten_by_jan = {}

    def _fetch_r(jan):
        items, _ = search_rakuten_by_jan(jan)
        if items:
            return jan, min(items, key=lambda x: x["price"])
        return jan, None

    with ThreadPoolExecutor(max_workers=3) as ex:
        for jan, item in ex.map(_fetch_r, jans_to_lookup):
            if item:
                rakuten_by_jan[jan] = item

    # 各JANで利益計算 → 保存
    for jan, y in yahoo_by_jan.items():
        kd   = keepa_cache.get(jan, {})
        r    = rakuten_by_jan.get(jan)
        name = y.get("name", kw)

        if _is_noise(name):
            continue

        ap = kd.get("amazon_price")
        if not ap:
            continue

        yp = y["price"]
        rp = r["price"] if r else None

        candidates = [p for p in [yp, rp] if p and p > 0]
        if not candidates:
            continue
        min_buy = min(candidates)

        if ap > min_buy * 4:
            continue  # JAN不一致の可能性

        profit = _calc_profit(ap, rp, yp, None)
        if not profit or profit <= 0:
            continue

        # ヤフオク補完（利益品のみ）
        yitems, _ = scrape_yahuoku(name, 30)
        ydata = _best_yafuoku(name, yitems)

        if ydata:
            profit = _calc_profit(ap, rp, yp, ydata["price"])
            if not profit or profit <= 0:
                continue

        image = y.get("image") or kd.get("image")
        asin  = kd.get("asin", "")
        if asin:
            base    = f"https://www.amazon.co.jp/dp/{asin}"
            amz_url = f"{base}?tag={AMAZON_ASSOCIATE_ID}" if AMAZON_ASSOCIATE_ID else base
        else:
            amz_url = amazon_search_url(name, jan)

        upsert_product({
            "jan_code":            jan,
            "product_name":        name,
            "category":            _CATEGORY_MAP.get(kw, "その他"),
            "amazon_price":        ap,
            "rakuten_price":       rp,
            "rakuten_url":         r["url"] if r else "",
            "yahoo_price":         yp,
            "yahoo_url":           y["url"],
            "yafuoku_price":       ydata["price"]    if ydata else None,
            "yafuoku_url":         ydata["url"]      if ydata else "",
            "yafuoku_end_time":    ydata["deadline"] if ydata else "",
            "amazon_url":          amz_url,
            "keepa_url":           keepa_url(name),
            "aucfan_url":          aucfan_url(name),
            "image_url":           image or "",
            "keyword":             kw,
            "estimated_profit":    profit,
            "sales_rank_drops_30": kd.get("sales_rank_drops_30"),
            "amazon_in_stock":     kd.get("amazon_in_stock"),
            "matched":             True,
        })


# ── メイン更新関数 ────────────────────────────────────────────
def update_inventory(keywords: list, on_complete=None):
    """キーワードリストを順に処理してDBを更新（別スレッドで実行）"""
    global _status
    with _lock:
        if _status["running"]:
            return
        _status.update({"running": True, "progress": 0,
                        "total": len(keywords), "error": None})
    _stop_flag.clear()
    init_db()

    try:
        for i, kw in enumerate(keywords):
            if _stop_flag.is_set():
                break
            with _lock:
                _status["current_kw"] = kw

            try:
                _update_one_keyword(kw)
            except Exception:
                pass

            with _lock:
                _status["progress"] = i + 1

            time.sleep(1.0)

    except Exception as e:
        with _lock:
            _status["error"] = str(e)
    finally:
        with _lock:
            _status.update({
                "running":    False,
                "last_run":   datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "current_kw": "",
            })
        if on_complete:
            try:
                on_complete()
            except Exception:
                pass
