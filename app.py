import os
import re
import time as _time
import threading
import requests
from functools import wraps
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import quote
from flask import Flask, render_template, request, jsonify, session, redirect
from dotenv import load_dotenv
from scraper import scrape_yahuoku, scrape_amazon_price
from sheets_handler import save_yahuoku_items, get_yahuoku_items
from database import (init_db, upsert_product, search_products,
                       count_products, get_stats, add_keyword, get_keywords)
from updater  import update_inventory, get_update_status, request_stop, _CATEGORY_MAP

load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))

app = Flask(__name__)
app.secret_key = os.getenv("FLASK_SECRET_KEY", os.urandom(32))
init_db()

ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")


def _admin_required(f):
    """セッション認証: 未ログインのGETはログイン画面へ、APIはJSONエラー"""
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("is_admin"):
            if request.method == "GET":
                return redirect("/admin/login")
            return jsonify({"error": "認証が必要です"}), 401
        return f(*args, **kwargs)
    return decorated

RAKUTEN_APP_ID       = os.getenv("RAKUTEN_APP_ID")
RAKUTEN_ACCESS_KEY   = os.getenv("RAKUTEN_ACCESS_KEY")
RAKUTEN_AFFILIATE_ID = os.getenv("RAKUTEN_AFFILIATE_ID", "")
YAHOO_CLIENT_ID      = os.getenv("YAHOO_CLIENT_ID")
YAHOO_VC_SID         = os.getenv("YAHOO_VC_SID", "")
YAHOO_VC_PID         = os.getenv("YAHOO_VC_PID", "")
AMAZON_ASSOCIATE_ID  = os.getenv("AMAZON_ASSOCIATE_ID", "")
KEEPA_API_KEY        = os.getenv("KEEPA_API_KEY", "")


# ── 自動更新キーワード一覧 ────────────────────────────────────
AUTO_KEYWORDS = [
    # ゲーム・ホビー
    "Nintendo Switch", "Nintendo Switch 2", "プレイステーション5", "Xbox", "Xbox Series X",
    "ポケモンカード", "遊戯王カード", "ワンピースカード", "ドラゴンボールカード",
    "MTGカード", "バトルスピリッツ",
    "レゴ", "プラモデル", "ガンプラ", "HGUC", "RG ガンプラ", "MG ガンプラ",
    "フィギュア", "アミーボ", "ボードゲーム", "ラジコン", "ドローン",
    "PS5コントローラー", "Joy-Con", "ねんどろいど", "figma フィギュア",
    "フィギュアーツ", "ポップアップパレード", "超合金",
    # カメラ・家電
    "カメラ", "デジタル一眼", "ミラーレスカメラ", "ビデオカメラ", "レンズ", "三脚",
    "Bluetooth スピーカー", "ワイヤレスイヤホン", "スマートウォッチ", "タブレット",
    "ゲーミングマウス", "ゲーミングキーボード", "モニター", "Webカメラ",
    "ルーター", "SSD", "ヘッドセット", "プロジェクター", "掃除ロボット", "電気シェーバー",
    "AirPods Pro", "Apple Watch", "iPad", "Kindle", "Galaxy Tab",
    "外付けSSD", "NVMe SSD", "4Kモニター", "ゲーミングヘッドセット",
    "ソニー カメラ", "キヤノン カメラ", "ニコン カメラ",
    "ソニー レンズ", "キヤノン レンズ",
    "ノイズキャンセリングイヤホン", "スマートスピーカー", "アクションカメラ",
    # ファッション
    "ブランド財布", "腕時計", "ブランドバッグ", "スニーカー", "ブランドサングラス", "ベルト",
    "ナイキ スニーカー", "アディダス スニーカー", "ニューバランス スニーカー",
    "コンバース スニーカー", "バンズ スニーカー",
    "セイコー 腕時計", "カシオ 腕時計", "シチズン 腕時計",
    "ノースフェイス リュック", "ポーター バッグ",
    # アウトドア
    "キャンプ用品", "テント", "登山用品", "釣り具", "ゴルフクラブ", "自転車",
    "サーフボード", "スキー板", "スノーボード",
    "バーベキューグリル", "キャンプ ランタン", "寝袋", "クーラーボックス", "アウトドアチェア",
    "釣り竿", "リール", "ゴルフドライバー", "ゴルフアイアン",
    "ロードバイク", "マウンテンバイク", "テニスラケット", "トレッキングポール",
    # 日用品・その他
    "電動工具", "ミシン", "ホットプレート", "空気清浄機", "加湿器",
    "コーヒーメーカー", "炊飯器", "電気圧力鍋", "ドライヤー", "ヘアアイロン",
    "電動歯ブラシ", "体重計", "血圧計", "ヨガマット", "ダンベル",
    "フードプロセッサー", "電気ケトル", "トースター",
    "ダイソン 掃除機", "コードレス掃除機", "布団乾燥機",
    "バルミューダ トースター", "シャープ 空気清浄機",
]


# ── /api/products キャッシュ（TTL 5分）───────────────────────
_cache: dict = {}
_CACHE_TTL   = 300  # seconds

def _cache_get(key):
    entry = _cache.get(key)
    if entry and _time.time() - entry["ts"] < _CACHE_TTL:
        return entry["data"]
    return None

def _cache_set(key, data):
    _cache[key] = {"data": data, "ts": _time.time()}

def invalidate_cache():
    _cache.clear()


# ── URL helpers ──────────────────────────────────────────────
def rakuten_aff_url(item_url):
    if not RAKUTEN_AFFILIATE_ID:
        return item_url
    return (f"https://hb.afl.rakuten.co.jp/hgc/{RAKUTEN_AFFILIATE_ID}/?"
            f"pc={quote(item_url, safe='')}&m={RAKUTEN_AFFILIATE_ID}")

def yahoo_aff_url(item_url):
    if not YAHOO_VC_SID or not YAHOO_VC_PID or not item_url:
        return item_url
    return (f"https://ck.jp.ap.valuecommerce.com/servlet/referral"
            f"?sid={YAHOO_VC_SID}&pid={YAHOO_VC_PID}&vc_url={quote(item_url, safe='')}")

def amazon_search_url(name, jan=""):
    query = jan if jan else name
    base  = f"https://www.amazon.co.jp/s?k={quote(query)}"
    return f"{base}&tag={AMAZON_ASSOCIATE_ID}" if AMAZON_ASSOCIATE_ID else base

def keepa_url(name):
    return f"https://keepa.com/#!search/5-{quote(name)}"

def aucfan_url(name):
    return f"https://aucfan.com/search1/?q={quote(name)}&s=end"


# ── Keepa API 一括JAN検索 ─────────────────────────────────────
# Amazon Japan(domain=5)の価格はJPYそのままで格納（÷100不要）

def keepa_lookup_by_jan(jan_codes: list) -> dict:
    """
    JANコードリストをKeepa APIで一括検索（最大100件/リクエスト）。
    Returns: {jan_code: {"amazon_price": int|None, "title": str, "image": str|None, "asin": str}, ...}
    """
    if not jan_codes or not KEEPA_API_KEY:
        return {}

    result = {}
    chunk_size = 100
    for i in range(0, len(jan_codes), chunk_size):
        chunk = jan_codes[i:i + chunk_size]
        try:
            data = requests.get(
                "https://api.keepa.com/product",
                params={
                    "key":    KEEPA_API_KEY,
                    "domain": 5,            # Japan
                    "code":   ",".join(chunk),
                    "stats":  1,
                },
                timeout=15,
            ).json()
            for product in data.get("products") or []:
                # EANリストは eanList フィールド
                eans = product.get("eanList") or []

                # Amazon実勢価格 = min(Amazon直販, マーケットプレイス新品)
                # csv[0]=Amazon直販, csv[1]=3rd party新品。Buy Box表示価格は安い方。
                # Amazon Japan の価格は JPY そのまま（÷100 不要）
                csv_data    = product.get("csv") or []
                candidates  = []
                for csv_idx in [0, 1]:
                    if csv_idx < len(csv_data) and csv_data[csv_idx]:
                        row    = csv_data[csv_idx]
                        prices = [row[j] for j in range(1, len(row), 2) if row[j] and row[j] > 0]
                        if prices:
                            candidates.append(prices[-1])

                # csv から取れない場合は stats.current を参照
                if not candidates:
                    stats   = product.get("stats") or {}
                    current = stats.get("current") or []
                    for idx in [0, 1]:
                        if idx < len(current) and current[idx] and current[idx] > 0:
                            candidates.append(current[idx])

                amazon_price = min(candidates) if candidates else None

                title  = product.get("title") or ""
                images = product.get("imagesCSV") or ""
                image  = None
                if images:
                    first = images.split(",")[0]
                    if first:
                        image = f"https://images-na.ssl-images-amazon.com/images/I/{first}"

                asin = product.get("asin") or ""

                # 月間販売推定（ランク降下回数 ≒ 最低販売数）
                sales_rank_drops_30 = stats.get("salesRankDrops30") if (stats := product.get("stats") or {}) else None

                # Amazon在庫有無（0=在庫あり, それ以外=在庫なし）
                avail = product.get("availabilityAmazon")
                amazon_in_stock = (1 if avail == 0 else 0) if avail is not None else None

                entry = {
                    "amazon_price":        amazon_price,
                    "title":               title,
                    "image":               image,
                    "asin":                asin,
                    "sales_rank_drops_30": sales_rank_drops_30,
                    "amazon_in_stock":     amazon_in_stock,
                }
                for jan in eans:
                    if not jan:
                        continue
                    jan_str = str(jan)
                    existing = result.get(jan_str)
                    if existing is None:
                        result[jan_str] = entry
                    else:
                        # 同じJANに複数ASIN（単品・セット品など）が存在する場合は
                        # Amazon価格が低い方を採用（セット品の高値で利益を過大評価しないため）
                        ep = existing["amazon_price"]
                        np = amazon_price
                        if np and (ep is None or np < ep):
                            result[jan_str] = entry
        except Exception:
            pass
    return result


# ── 楽天 Product Search ───────────────────────────────────────
def _rakuten_product_search(params):
    url  = "https://openapi.rakuten.co.jp/ichibaproduct/api/Product/Search/20250801"
    base = {"applicationId": RAKUTEN_APP_ID, "accessKey": RAKUTEN_ACCESS_KEY, "format": "json"}
    try:
        data = requests.get(url, params={**base, **params}, timeout=10).json()
        if "error" in data:
            return [], data.get("error_description", data["error"])
        items = []
        for entry in data.get("Products", []):
            p     = entry.get("Product", entry)
            price = (p.get("usedExcludeSalesMinPrice") or
                     p.get("salesMinPrice") or
                     p.get("minPrice") or 0)
            if not price:
                continue
            items.append({
                "name":  p.get("productName", ""),
                "price": int(price),
                "url":   rakuten_aff_url(p.get("productUrlPC", "")),
                "image": p.get("mediumImageUrl") or None,
                "jan":   p.get("productCode", ""),
            })
        return [i for i in items if i["price"] >= 2000], None
    except Exception as e:
        return [], str(e)

def search_rakuten(keyword, hits=30):
    return _rakuten_product_search({"keyword": keyword, "hits": hits})

def search_rakuten_by_jan(jan_code):
    url    = "https://openapi.rakuten.co.jp/ichibaproduct/api/Product/Search/20250801"
    params = {"applicationId": RAKUTEN_APP_ID, "accessKey": RAKUTEN_ACCESS_KEY,
              "productCode": jan_code, "hits": 5, "format": "json"}
    try:
        data = requests.get(url, params=params, timeout=10).json()
        if "error" in data:
            return [], data.get("error_description", data["error"])
        items = []
        for entry in data.get("Products", []):
            p     = entry.get("Product", entry)
            price = (p.get("usedExcludeSalesMinPrice") or
                     p.get("salesMinPrice") or
                     p.get("minPrice") or 0)
            if not price:
                continue
            items.append({
                "name":  p.get("productName", ""),
                "price": int(price),
                "url":   rakuten_aff_url(p.get("productUrlPC", "")),
                "image": p.get("mediumImageUrl") or None,
                "jan":   p.get("productCode", ""),
            })
        return items, None
    except Exception as e:
        return [], str(e)


# ── Yahoo! Shopping ──────────────────────────────────────────
_YAHOO_BANDS_QUICK = [          # ライブ検索用: 2リクエスト → 最大200件
    {"price_from": 3000,  "price_to": 14999},
    {"price_from": 15000},
]

_YAHOO_BANDS_DEEP = [           # バックグラウンド更新用: 5バンド × 2ページ = 10リクエスト → 最大1,000件
    {"price_from": 3000,  "price_to": 5999},
    {"price_from": 6000,  "price_to": 14999},
    {"price_from": 15000, "price_to": 29999},
    {"price_from": 30000, "price_to": 59999},
    {"price_from": 60000},
]


def search_yahoo(keyword, deep=False):
    """
    deep=False: 2リクエスト (最大200件) — ライブ検索、即レスポンス優先
    deep=True : 5バンド × 2ページ = 10リクエスト (最大1,000件) — バックグラウンド更新用
    """
    url   = "https://shopping.yahooapis.jp/ShoppingWebService/V3/itemSearch"
    bands = _YAHOO_BANDS_DEEP if deep else _YAHOO_BANDS_QUICK
    pages = [1, 101] if deep else [1]   # deep は各バンドを2ページ取得

    all_items = []
    seen_jans = set()
    first_err = None

    for band in bands:
        for start in pages:
            try:
                params = {"appid": YAHOO_CLIENT_ID, "query": keyword,
                          "results": 100, "sort": "+price", "start": start, **band}
                data = requests.get(url, params=params, timeout=10).json()
                if "Error" in data:
                    if not first_err:
                        first_err = data.get("Message", "Yahoo API error")
                    break  # このバンドのページネーションを中断
                hits = data.get("hits", [])
                if not hits:
                    break  # 結果が空なら次のバンドへ
                for hit in hits:
                    jan = hit.get("janCode", "")
                    if jan and jan in seen_jans:
                        continue
                    if jan:
                        seen_jans.add(jan)
                    image = hit["image"].get("medium", "") if hit.get("image") else ""
                    all_items.append({
                        "name":  hit.get("name", ""),
                        "price": hit.get("price", 0),
                        "url":   yahoo_aff_url(hit.get("url", "")),
                        "image": image or None,
                        "jan":   jan,
                    })
            except Exception as e:
                if not first_err:
                    first_err = str(e)

    return [i for i in all_items if i["price"] >= 2000], first_err


# ── 商品名類似度 ─────────────────────────────────────────────
def name_similarity(a, b):
    def tokens(s):
        return set(re.findall(r'[A-Za-z0-9]+|[ァ-ヶ]+|[一-龯]+', s.upper()))
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


# ── 同一商品ペアを最大 max_results 件返す ──────────────────
def find_all_pairs(rakuten_items, yahoo_items, max_results=20):
    """
    (pairs, keepa_cache) を返す。
      pairs      : [(r_item_or_None, y_item_or_None, matched), ...]
      keepa_cache: {jan_code: keepa_entry_dict} （Keepa取得分）
    """
    pairs    = []
    used_jan = set()

    # Phase 1: 楽天・Yahoo! 双方にJANコードが存在するペアを直接マッチ
    if rakuten_items and yahoo_items:
        r_by_jan = {i["jan"]: i for i in rakuten_items if i.get("jan")}
        y_by_jan = {i["jan"]: i for i in yahoo_items   if i.get("jan")}
        common   = set(r_by_jan) & set(y_by_jan)
        for jan in sorted(common, key=lambda j: min(r_by_jan[j]["price"], y_by_jan[j]["price"])):
            if len(pairs) >= max_results:
                break
            pairs.append((r_by_jan[jan], y_by_jan[jan], True))
            used_jan.add(jan)

    # Phase 2: 残りYahoo! JANをKeepa APIで一括検索（旧: 楽天個別API呼び出しループを廃止）
    keepa_cache = {}
    if len(pairs) < max_results:
        remaining_y = sorted(
            [i for i in yahoo_items if i.get("jan") and i["jan"] not in used_jan],
            key=lambda x: x["price"]
        )[: max_results - len(pairs) + 3]

        if remaining_y:
            jan_list    = [y["jan"] for y in remaining_y]
            # Phase 1 マッチ済みJANもKeepaキャッシュに含めて updater で活用
            all_jans    = list(used_jan) + jan_list
            keepa_cache = keepa_lookup_by_jan(all_jans)

            for y_item in remaining_y:
                if len(pairs) >= max_results:
                    break
                jan = y_item["jan"]
                if jan in keepa_cache:
                    pairs.append((None, y_item, True))
                    used_jan.add(jan)

    # Phase 3: JANなし・マッチなし → 名前類似度フォールバック（API呼び出し不要）
    if not pairs:
        if rakuten_items and yahoo_items:
            best_score, best_pair = 0.0, None
            for r in rakuten_items:
                for y in yahoo_items:
                    s = name_similarity(r["name"], y["name"])
                    if s > best_score:
                        best_score, best_pair = s, (r, y)
            if best_score >= 0.4 and best_pair:
                pairs.append((best_pair[0], best_pair[1], True))
            else:
                r = min(rakuten_items, key=lambda x: x["price"])
                y = min(yahoo_items,   key=lambda x: x["price"])
                pairs.append((r, y, False))
        elif rakuten_items:
            pairs.append((min(rakuten_items, key=lambda x: x["price"]), None, False))
        elif yahoo_items:
            pairs.append((None, min(yahoo_items, key=lambda x: x["price"]), False))

    return pairs, keepa_cache


# ── 比較オブジェクト生成 ─────────────────────────────────────
def build_comparison(keyword, rakuten_item, yahoo_item, matched=False):
    rep   = rakuten_item or yahoo_item or {}
    image = rep.get("image") or None
    name  = rep.get("name") or keyword
    jan   = rep.get("jan") or ""

    if not rakuten_item and not yahoo_item:
        return None

    return {
        "keyword":    keyword,
        "image":      image,
        "name":       name[:60],
        "jan":        jan,
        "rakuten":    rakuten_item,
        "yahoo":      yahoo_item,
        "amazon_url": amazon_search_url(name, jan),
        "keepa_url":  keepa_url(name),
        "aucfan_url": aucfan_url(name),
        "matched":    matched,
    }


# ── ルート ───────────────────────────────────────────────────
@app.route("/")
def index():
    return render_template("index.html")


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if session.get("is_admin"):
        return redirect("/admin")
    error = None
    if request.method == "POST":
        pw = request.form.get("password", "")
        if ADMIN_PASSWORD and pw == ADMIN_PASSWORD:
            session["is_admin"] = True
            return redirect("/admin", 303)  # 303: POST後のリダイレクトはGETで行う
        error = "パスワードが違います"
    return render_template("admin_login.html", error=error)


@app.route("/admin/logout", methods=["POST"])
def admin_logout():
    session.clear()
    return redirect("/")


@app.route("/admin")
@_admin_required
def admin_page():
    return render_template("admin.html")


@app.route("/search")
def search():
    keyword = request.args.get("keyword", "").strip()
    if not keyword:
        return jsonify({"error": "キーワードを入力してください"}), 400

    with ThreadPoolExecutor(max_workers=2) as ex:
        f_rakuten = ex.submit(search_rakuten, keyword)
        f_yahoo   = ex.submit(search_yahoo,   keyword)
        rakuten_items, rakuten_err = f_rakuten.result()
        yahoo_items,   yahoo_err   = f_yahoo.result()

    pairs, keepa_cache = find_all_pairs(rakuten_items, yahoo_items, max_results=10)

    warnings      = []
    has_unmatched = False
    if rakuten_err: warnings.append(f"楽天: {rakuten_err}")
    if yahoo_err:   warnings.append(f"Yahoo!: {yahoo_err}")

    comparisons = []
    for r_item, y_item, matched in pairs:
        comp = build_comparison(keyword, r_item, y_item, matched)
        if comp:
            # KeepaキャッシュからAmazon価格を補完
            jan = comp.get("jan", "")
            if jan and jan in keepa_cache:
                kd = keepa_cache[jan]
                comp["amazon_price_keepa"] = kd.get("amazon_price")
                if not comp.get("image") and kd.get("image"):
                    comp["image"] = kd["image"]
            if not matched:
                has_unmatched = True
            comparisons.append(comp)

    if has_unmatched:
        warnings.append("楽天・Yahoo!: JANコード不一致のため別商品が含まれています")

    return jsonify({"comparisons": comparisons, "keyword": keyword, "warnings": warnings})


@app.route("/api/search")
def api_search():
    """
    ライブ検索: Yahoo JAN起点フロー
      1. Yahoo キーワード検索 → JAN取得
      2. Keepa 一括検索（全Yahoo JAN）
      3. 楽天 JAN直接検索（Keepaヒット済みの上位30件を並列）
      4. 結果をまとめてDB保存・表示
    """
    keyword = request.args.get("keyword", "").strip()
    if not keyword:
        return jsonify({"error": "キーワードが必要です"}), 400

    from updater import _is_noise

    # ── Step 1: Yahoo キーワード検索 ────────────────────────────
    y_items, _ = search_yahoo(keyword)

    # JAN別に最安値（ノイズ除外）
    yahoo_by_jan = {}
    for item in (y_items or []):
        jan = item.get("jan", "")
        if not jan or _is_noise(item.get("name", "")):
            continue
        if jan not in yahoo_by_jan or item["price"] < yahoo_by_jan[jan]["price"]:
            yahoo_by_jan[jan] = item

    # ── Step 2: Keepa 一括検索 ───────────────────────────────────
    jan_list    = list(yahoo_by_jan.keys())
    keepa_cache = keepa_lookup_by_jan(jan_list) if jan_list else {}

    # ── Step 3: 楽天 JAN直接検索（上位30件を並列）────────────────
    # Amazon価格/Yahoo価格の比率が高いもの（利益ポテンシャル大）から優先
    jans_with_ap = [
        j for j in jan_list
        if keepa_cache.get(j, {}).get("amazon_price")
    ]
    jans_with_ap.sort(
        key=lambda j: keepa_cache[j]["amazon_price"] / yahoo_by_jan[j]["price"],
        reverse=True,
    )
    jans_to_lookup = jans_with_ap[:30]

    rakuten_by_jan = {}

    def _fetch_rakuten_by_jan(jan):
        items, _ = search_rakuten_by_jan(jan)
        if items:
            return jan, min(items, key=lambda x: x["price"])
        return jan, None

    with ThreadPoolExecutor(max_workers=5) as ex:
        for jan, item in ex.map(_fetch_rakuten_by_jan, jans_to_lookup):
            if item:
                rakuten_by_jan[jan] = item

    # ── Step 4: 結果まとめ ───────────────────────────────────────
    products    = []
    saved_count = 0

    for jan in jan_list:
        y    = yahoo_by_jan[jan]
        r    = rakuten_by_jan.get(jan)
        kd   = keepa_cache.get(jan, {})
        name = y.get("name", keyword)

        if _is_noise(name):
            continue

        ap    = kd.get("amazon_price")
        yp    = y["price"]
        rp    = r["price"] if r else None
        image = y.get("image") or kd.get("image")

        asin = kd.get("asin", "")
        if asin:
            base    = f"https://www.amazon.co.jp/dp/{asin}"
            amz_url = f"{base}?tag={AMAZON_ASSOCIATE_ID}" if AMAZON_ASSOCIATE_ID else base
        else:
            amz_url = amazon_search_url(name, jan)

        profit = None
        if ap:
            candidates = [p for p in [yp, rp] if p and p > 0]
            if candidates:
                min_buy = min(candidates)
                if ap <= min_buy * 4:
                    profit = int(ap * 0.9 - min_buy - 600)

        srd30      = kd.get("sales_rank_drops_30")
        amz_in_stk = kd.get("amazon_in_stock")

        prod = {
            "jan":                 jan,
            "name":                name[:60],
            "image":               image,
            "rakuten_price":       rp,
            "rakuten_url":         r["url"] if r else "",
            "yahoo_price":         yp,
            "yahoo_url":           y["url"],
            "amazon_price":        ap,
            "amazon_url":          amz_url,
            "keepa_url":           keepa_url(name),
            "estimated_profit":    profit,
            "sales_rank_drops_30": srd30,
            "amazon_in_stock":     amz_in_stk,
            "saved":               False,
        }

        if profit and profit > 0:
            upsert_product({
                "jan_code":            jan,
                "product_name":        name,
                "category":            _CATEGORY_MAP.get(keyword, "その他"),
                "amazon_price":        ap,
                "rakuten_price":       rp,
                "rakuten_url":         r["url"] if r else "",
                "yahoo_price":         yp,
                "yahoo_url":           y["url"],
                "yafuoku_price":       None,
                "yafuoku_url":         "",
                "yafuoku_end_time":    "",
                "amazon_url":          amz_url,
                "keepa_url":           keepa_url(name),
                "aucfan_url":          aucfan_url(name),
                "image_url":           image or "",
                "keyword":             keyword,
                "estimated_profit":    profit,
                "sales_rank_drops_30": srd30,
                "amazon_in_stock":     amz_in_stk,
                "matched":             True,
            })
            prod["saved"] = True
            saved_count  += 1

        products.append(prod)

    # 利益降順ソート
    products.sort(key=lambda x: x.get("estimated_profit") or -999999, reverse=True)

    # キーワードは結果に関わらず常に登録（次回更新で再チェックするため）
    keyword_added = add_keyword(keyword)
    if saved_count > 0:
        invalidate_cache()

    return jsonify({
        "products":      products,
        "keyword":       keyword,
        "total":         len(products),
        "saved_count":   saved_count,
        "keyword_added": keyword_added,
    })


@app.route("/api/amazon")
def api_amazon():
    keyword   = request.args.get("keyword", "").strip()
    condition = request.args.get("condition", "new")
    if not keyword:
        return jsonify({"price": None, "error": "キーワードが必要です"})
    price, err = scrape_amazon_price(keyword, condition)
    return jsonify({"price": price, "error": err})


@app.route("/api/yahuoku")
def api_yahuoku():
    keyword = request.args.get("keyword", "").strip()
    if not keyword:
        return jsonify({"error": "キーワードを入力してください"}), 400

    items, err = scrape_yahuoku(keyword, max_items=20)

    warnings = []
    if err:
        warnings.append(f"スクレイピングエラー: {err}")

    if items:
        saved, sheet_err = save_yahuoku_items(keyword, items)
        if sheet_err and "未設定" not in sheet_err:
            warnings.append(f"シート保存: {sheet_err}")

    return jsonify({"keyword": keyword, "items": items, "count": len(items), "warnings": warnings})


@app.route("/api/yahuoku/sheet")
def api_yahuoku_sheet():
    keyword = request.args.get("keyword", "").strip()
    items, err = get_yahuoku_items(keyword=keyword, limit=50)
    return jsonify({"keyword": keyword, "items": items, "error": err})


@app.route("/status")
def status():
    return {"status": "ok"}


# ── DB検索（キャッシュ付き）─────────────────────────────────
@app.route("/api/products")
def api_products():
    keyword         = request.args.get("keyword",  "").strip()
    category        = request.args.get("category", "").strip()
    page            = max(0, int(request.args.get("page", 0)))
    limit           = min(int(request.args.get("limit", 50)), 200)
    profit_positive = request.args.get("profit_positive", "0") == "1"

    cache_key = (keyword, category, page, limit, profit_positive)
    cached = _cache_get(cache_key)
    if cached:
        return jsonify(cached)

    offset = page * limit
    rows   = search_products(keyword=keyword, category=category,
                             profit_positive=profit_positive,
                             offset=offset, limit=limit)
    total  = count_products(keyword=keyword, category=category,
                            profit_positive=profit_positive)
    data   = {
        "products": rows,
        "total":    total,
        "page":     page,
        "limit":    limit,
        "stats":    get_stats(),
    }
    _cache_set(cache_key, data)
    return jsonify(data)


# ── キーワード一覧 API ────────────────────────────────────────
@app.route("/api/keywords")
def api_keywords():
    db_kws  = get_keywords()
    all_kws = list(dict.fromkeys(AUTO_KEYWORDS + db_kws))
    return jsonify({
        "keywords":    all_kws,
        "auto_count":  len(AUTO_KEYWORDS),
        "db_count":    len(db_kws),
    })


# ── 在庫更新（バックグラウンド実行）────────────────────────────
def _merged_keywords():
    """AUTO_KEYWORDS + DBキーワードを重複排除してマージ"""
    return list(dict.fromkeys(AUTO_KEYWORDS + get_keywords()))


@app.route("/api/update", methods=["POST"])
@_admin_required
def api_update_start():
    if get_update_status()["running"]:
        return jsonify({"error": "更新中です"}), 409
    keywords = _merged_keywords()
    if not keywords:
        return jsonify({"error": "keywords が必要です"}), 400
    threading.Thread(
        target=update_inventory,
        args=(keywords,),
        kwargs={"on_complete": invalidate_cache},
        daemon=True,
    ).start()
    return jsonify({"message": "更新を開始しました", "total": len(keywords)})


@app.route("/api/update/stop", methods=["POST"])
@_admin_required
def api_update_stop():
    request_stop()
    return jsonify({"message": "停止リクエストを送りました"})


@app.route("/api/update/status")
def api_update_status_route():
    return jsonify(get_update_status())


@app.route("/api/update/schedule")
def api_update_schedule():
    try:
        job      = _scheduler.get_jobs()[0]
        next_run = job.next_run_time.strftime("%m/%d %H:%M") if job.next_run_time else "未設定"
    except Exception:
        next_run = "未設定"
    return jsonify({"next_run": next_run, "schedule": "毎日 3:00・15:00"})


# ── APScheduler（1日2回自動更新）────────────────────────────
def _scheduled_update():
    if not get_update_status()["running"]:
        threading.Thread(
            target=update_inventory,
            args=(_merged_keywords(),),
            kwargs={"on_complete": invalidate_cache},
            daemon=True,
        ).start()

import atexit
from apscheduler.schedulers.background import BackgroundScheduler

_scheduler = BackgroundScheduler(timezone="Asia/Tokyo")
_scheduler.add_job(_scheduled_update, "cron", hour="3,15", minute=0)

# Flask debug モードでは2プロセス起動するため、ワーカープロセスのみ開始
if not app.debug or os.environ.get("WERKZEUG_RUN_MAIN") == "true":
    _scheduler.start()
    atexit.register(lambda: _scheduler.shutdown(wait=False))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8080, debug=True)
