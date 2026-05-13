"""
scraper.py — スクレイピングモジュール
  - ヤフオク: 商品名/価格/即決価格/入札数/残り時間/URL/画像
  - Amazon  : 最安値（ベストエフォート）
"""

import requests
from bs4 import BeautifulSoup
from urllib.parse import quote

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ja,en-US;q=0.9,en;q=0.8",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}


def _parse_price(text: str) -> int:
    digits = "".join(c for c in text if c.isdigit())
    return int(digits) if digits else 0


def _abs_url(href: str) -> str:
    if href.startswith("http"):
        return href
    return "https://auctions.yahoo.co.jp" + href


# ── ヤフオク ──────────────────────────────────────────────────
def scrape_yahuoku(keyword: str, max_items: int = 20) -> tuple:
    """
    ヤフオク検索結果をスクレイピング（終了が近い順）。
    即決価格(buynow)がある場合は優先取得。
    Returns: (items, error)
    """
    search_url = (
        "https://auctions.yahoo.co.jp/search/search"
        f"?p={quote(keyword)}&va={quote(keyword)}"
        f"&exflg=1&b=1&n={min(max_items, 50)}&s1=end&o1=a&istatus=1"
    )

    try:
        resp = requests.get(search_url, headers=_HEADERS, timeout=15)
        resp.raise_for_status()
    except requests.exceptions.Timeout:
        return [], "タイムアウト（15秒）"
    except requests.exceptions.HTTPError as e:
        return [], f"HTTP エラー: {e}"
    except Exception as e:
        return [], f"接続エラー: {e}"

    soup = BeautifulSoup(resp.text, "html.parser")

    products = (
        soup.select("li.Product") or
        soup.select("article.Product") or
        soup.select(".l-gridLayout__item") or
        soup.select(".l-listLayout__item")
    )

    if not products:
        title = soup.title.string if soup.title else "不明"
        return [], f"商品要素が見つかりません（ページ: {title}）"

    items = []
    for p in products[:max_items]:
        try:
            a = (
                p.select_one("h3.Product__title a") or
                p.select_one(".Product__titleLink") or
                p.select_one("a[class*='title']") or
                p.select_one("h3 a") or
                p.select_one("a")
            )
            if not a:
                continue

            name = a.get_text(strip=True)
            url  = _abs_url(a.get("href", ""))

            # 現在価格（入札価格）
            price_el = (
                p.select_one(".Product__priceValue") or
                p.select_one("[class*='priceValue']") or
                p.select_one(".Product__price span") or
                p.select_one("[class*='price']")
            )
            price = _parse_price(price_el.get_text()) if price_el else 0

            # 即決価格（buynow）— 複数セレクタでフォールバック
            buynow_el = (
                p.select_one(".Product__priceBuyNow") or
                p.select_one("[class*='buyNow']") or
                p.select_one("[class*='BuyNow']") or
                p.select_one("[class*='immediate']") or
                p.select_one("[class*='Immediate']")
            )
            buynow = _parse_price(buynow_el.get_text()) if buynow_el else None
            # 即決価格が現在価格と同値（パース誤り）なら除去
            if buynow and buynow == price:
                buynow = None

            # 残り時間
            time_el = (
                p.select_one(".Product__time") or
                p.select_one("[class*='remainingTime']") or
                p.select_one("[class*='time']")
            )
            deadline = time_el.get_text(strip=True) if time_el else "不明"

            # 入札数
            bid_el = (
                p.select_one(".Product__bid") or
                p.select_one("[class*='bid']")
            )
            bids = bid_el.get_text(strip=True) if bid_el else "-"

            # サムネイル
            img   = p.select_one("img")
            image = img.get("src", "") if img else ""

            if name and url:
                items.append({
                    "name":     name[:80],
                    "price":    price,
                    "buynow":   buynow,   # 即決価格（None = 即決なし）
                    "deadline": deadline,
                    "bids":     bids,
                    "url":      url,
                    "image":    image,
                })

        except Exception:
            continue

    return items, None


# ── Amazon ───────────────────────────────────────────────────
def scrape_amazon_price(keyword: str, condition: str = "new") -> tuple:
    """
    Amazon.co.jp 検索結果（関連性順）の上位アイテムから価格を取得。
    condition: 'new'=新品 / 'used'=中古（p_n_condition-type フィルタ）
    Returns: (price_or_None, error_or_None)
    """
    url = f"https://www.amazon.co.jp/s?k={quote(keyword)}"
    if condition == "new":
        url += "&rh=p_n_condition-type%3A2224032051"
    elif condition == "used":
        url += "&rh=p_n_condition-type%3A2665399051"
    try:
        resp = requests.get(url, headers=_HEADERS, timeout=10)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

        # 検索結果アイテムのみを対象に価格を取得（広告・バナー除外）
        for result in soup.select('[data-component-type="s-search-result"]')[:8]:
            price_el = result.select_one(".a-price .a-offscreen")
            if not price_el:
                continue
            price = _parse_price(price_el.get_text())
            if price >= 300:   # 明らかに関係ない激安品を除外
                return price, None

        return None, "価格取得不可"
    except requests.exceptions.Timeout:
        return None, "タイムアウト"
    except Exception as e:
        return None, str(e)


# ── CLI テスト ────────────────────────────────────────────────
if __name__ == "__main__":
    import sys
    kw = sys.argv[1] if len(sys.argv) > 1 else "Nintendo Switch"
    print(f"=== ヤフオク: {kw} ===")
    results, err = scrape_yahuoku(kw, max_items=5)
    if err:
        print(f"エラー: {err}")
    else:
        for i, item in enumerate(results, 1):
            bn = f"  即決¥{item['buynow']:,}" if item["buynow"] else ""
            print(f"[{i}] {item['name'][:50]}")
            print(f"     現在¥{item['price']:,}{bn}  入札:{item['bids']}  残:{item['deadline']}")
    print(f"\n=== Amazon: {kw} ===")
    price, err = scrape_amazon_price(kw)
    print(f"最安値: ¥{price:,}" if price else f"取得不可: {err}")
